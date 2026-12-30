"""Turns SD card recordings into short, cacheable HLS segments."""
import bisect
from collections import namedtuple
import datetime as dt
import hashlib
import logging
import struct
import subprocess
import threading

from service import PLAY, CameraError

log = logging.getLogger('tapo.media')
SEGMENT = 10
SETTLE = 60  # the camera cannot serve the last minute
Piece = namedtuple('Piece', 'start length')


def plan(recordings, start, end, now):
    """Non-overlapping pieces covering [start, end), cut on a fixed grid so every
    viewer and every seek shares the same cached segments."""
    pieces = []
    cursor = 0
    for first, last in sorted((r[0], r[1]) for r in recordings):
        first = max(first, cursor)
        growing = last > now-2*SETTLE
        last = min(last, now-SETTLE)
        while first < last:
            stop = first-first % SEGMENT+SEGMENT
            if stop-first < 2:
                stop += SEGMENT  # avoid slivers shorter than a keyframe interval
            stop = min(last, stop)
            if 0 < last-stop < 2 and not growing:
                stop = last
            # A cut-short tail would get a new cache key every second.
            if growing and stop % SEGMENT:
                break
            if stop > start and first < end:
                pieces.append(Piece(first, stop-first))
            first = stop
        cursor = max(cursor, first)
    return pieces


def playlist(pieces, start):
    # A segment may carry up to one extra keyframe interval beyond EXTINF.
    longest = max(p.length for p in pieces)+4
    lines = ['#EXTM3U', '#EXT-X-VERSION:6', f'#EXT-X-TARGETDURATION:{longest}',
             '#EXT-X-PLAYLIST-TYPE:VOD', '#EXT-X-INDEPENDENT-SEGMENTS',
             f'#EXT-X-START:TIME-OFFSET={max(0, start-pieces[0].start)},PRECISE=YES']
    previous = None
    for piece in pieces:
        if previous is None or previous.start+previous.length != piece.start or piece.start % 86400 == 0:
            if previous is not None:
                lines.append('#EXT-X-DISCONTINUITY')
        # Anchor every segment to its nominal wall time so playback time cannot drift.
        moment = dt.datetime.fromtimestamp(piece.start, dt.timezone.utc)
        lines.append('#EXT-X-PROGRAM-DATE-TIME:'+moment.strftime('%Y-%m-%dT%H:%M:%S.000Z'))
        lines += [f'#EXTINF:{piece.length:.3f},', f'/segment/{piece.start}-{piece.length}.ts']
        previous = piece
    return '\n'.join(lines+['#EXT-X-ENDLIST', ''])


# -- MPEG-TS analysis and clean remuxing --------------------------------------
#
# The camera's TS packets carry a complete, monotonic PES PTS for every video
# frame, but the absolute value is a running stream counter, not wall time.
# ffmpeg's TS demuxer also mishandles the camera's SEI-after-slice packets and
# loses many PTS values.  We therefore parse the PES/AU structure ourselves,
# hash IDR slice NAL units to recognise keyframe boundaries between chunks,
# strip SEI type 6, and write a clean unencrypted TS with normalised PTS for
# ffmpeg to stream-copy.

_MASK33 = (1 << 33)-1


def _crc32_mpeg(data):
    crc = 0xffffffff
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04c11db7) & 0xffffffff if crc & 0x80000000 else (crc << 1) & 0xffffffff
    return crc


def _ts_packets(data):
    n = len(data)
    i = 0
    while i+188 <= n:
        if data[i] != 0x47:
            i += 1
            continue
        b1, b2, b3 = data[i+1], data[i+2], data[i+3]
        pusi = bool(b1 & 0x40)
        pid = ((b1 & 0x1f) << 8) | b2
        afc = (b3 >> 4) & 3
        off = 4
        if afc in (2, 3):
            if off >= 188:
                i += 188
                continue
            off += 1+data[i+4]
        payload = data[i+off:i+188] if afc in (1, 3) and off <= 188 else b''
        yield pid, pusi, payload
        i += 188


def _find_video_pid(data):
    packets = list(_ts_packets(data))
    pmt_pid = None
    for pid, pusi, payload in packets:
        if pid == 0 and pusi and payload:
            try:
                sec = payload[1+payload[0]:]
                if sec[0] == 0:
                    pmt_pid = ((sec[10] & 0x1f) << 8) | sec[11]
            except IndexError:
                pass
            if pmt_pid:
                break
    if pmt_pid is not None:
        for pid, pusi, payload in packets:
            if pid != pmt_pid or not pusi or not payload:
                continue
            try:
                sec = payload[1+payload[0]:]
                pos = 12+(((sec[10] & 0x0f) << 8) | sec[11])
                while pos+4 < len(sec):
                    stream_type = sec[pos]
                    epid = ((sec[pos+1] & 0x1f) << 8) | sec[pos+2]
                    eslen = ((sec[pos+3] & 0x0f) << 8) | sec[pos+4]
                    if stream_type == 0x1b:
                        return epid
                    pos += 5+eslen
            except IndexError:
                pass
    counts = {}
    for pid, pusi, payload in packets:
        if pusi and payload[:4] == b'\0\0\1\xe0':
            counts[pid] = counts.get(pid, 0)+1
    return max(counts, key=counts.get) if counts else None


def _split_nals(payload):
    n = len(payload)
    starts = []
    i = payload.find(b'\0\0\1')
    while i >= 0:
        # A preceding zero belongs to a four-byte start code.
        wide = i > 0 and payload[i-1] == 0
        starts.append((i-1, 4) if wide else (i, 3))
        i = payload.find(b'\0\0\1', i+3)
    out = []
    for k, (start, sc) in enumerate(starts):
        end = starts[k+1][0] if k+1 < len(starts) else n
        nal = payload[start+sc:end]
        if nal:
            out.append(nal)
    return out


def _strip_sei(payload):
    nals = _split_nals(payload)
    if not nals:
        return payload
    return b''.join(b'\0\0\0\1'+nal for nal in nals if (nal[0] & 0x1f) != 6)


class _Bits:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def bit(self):
        value = (self.data[self.pos >> 3] >> (7-(self.pos & 7))) & 1
        self.pos += 1
        return value

    def bits(self, n):
        value = 0
        for _ in range(n):
            value = (value << 1) | self.bit()
        return value

    def ue(self):
        zeros = 0
        while self.bit() == 0:
            zeros += 1
        return (1 << zeros)-1+(self.bits(zeros) if zeros else 0)


def _sps_fps(nal):
    """Frame rate from an H.264 SPS VUI timing block, or None."""
    try:
        raw = bytearray()
        zeros = 0
        for byte in nal[1:]:
            if zeros >= 2 and byte == 3:
                zeros = 0
                continue
            raw.append(byte)
            zeros = zeros+1 if byte == 0 else 0
        bits = _Bits(bytes(raw))
        profile = bits.bits(8)
        bits.bits(8)
        bits.bits(8)
        bits.ue()
        if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
            chroma = bits.ue()
            if chroma == 3:
                bits.bit()
            bits.ue()
            bits.ue()
            bits.bit()
            if bits.bit():
                count = 8 if chroma != 3 else 12
                for i in range(count):
                    if bits.bit():
                        size = 16 if i < 6 else 64
                        last = nxt = 8
                        for _ in range(size):
                            if nxt:
                                nxt = (last+bits.ue()-32) % 256
                            last = nxt if nxt else last
        bits.ue()
        poc = bits.ue()
        if poc == 0:
            bits.ue()
        elif poc == 1:
            bits.bit()
            bits.ue()
            bits.ue()
            for _ in range(bits.ue()):
                bits.ue()
        bits.ue()
        bits.bit()
        bits.ue()
        bits.ue()
        if not bits.bit():
            bits.bit()
        bits.bit()
        if bits.bit():
            for _ in range(4):
                bits.ue()
        if not bits.bit():
            return None
        if bits.bit():
            ar = bits.bits(8)
            if ar == 255:
                bits.bits(32)
        if bits.bit():
            bits.bit()
        if bits.bit():
            bits.bits(3)
            bits.bit()
            if bits.bit():
                bits.bits(24)
        if bits.bit():
            bits.ue()
            bits.ue()
        if bits.bit():
            num = bits.bits(32)
            scale = bits.bits(32)
            bits.bit()
            if num:
                return scale/(2*num)
    except (IndexError, ValueError):
        pass
    return None


def _parse_video(data, normalize=True):
    """Decode video PES access units from the camera TS.

    Returns a list of frame dicts with key/hash/pts (raw PES PTS or None),
    payload (original PES payload) and clean (SEI-free payload).
    """
    pid = _find_video_pid(data)
    if pid is None:
        raise CameraError('api', 'the clip has no video stream')
    units = []
    current = None
    for pkt_pid, pusi, payload in _ts_packets(data):
        if pkt_pid != pid:
            continue
        if pusi:
            if current is not None:
                units.append(bytes(current))
            current = bytearray(payload)
        elif current is not None:
            current += payload
    if current is not None:
        units.append(bytes(current))
    frames = []
    pending = b''
    for raw in units:
        if raw[:3] != b'\0\0\1':
            continue
        flags = raw[7]
        hlen = raw[8]
        pd = (flags >> 6) & 3
        pts = None
        if pd in (2, 3) and len(raw) >= 14:
            b = raw[9:14]
            pts = (((b[0] >> 1) & 7) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)
        payload = pending+raw[9+hlen:]
        nals = _split_nals(payload)
        slices = [n for n in nals if (n[0] & 0x1f) in (1, 5)]
        if not slices:
            pending = payload
            continue
        pending = b''
        key = any((n[0] & 0x1f) == 5 for n in slices)
        digest = None
        if key:
            idr = [n for n in slices if (n[0] & 0x1f) == 5]
            digest = hashlib.md5(b''.join(idr)).hexdigest()
        frames.append({'pts': pts, 'key': key, 'hash': digest, 'payload': payload,
                       'clean': _strip_sei(payload)})
    if not frames:
        raise CameraError('api', 'the clip has no video frames')
    # Find nominal frame rate from SPS for timestamp fallback.
    fps = None
    for frame in frames[:3]:
        for nal in _split_nals(frame['payload']):
            if (nal[0] & 0x1f) == 7:
                fps = _sps_fps(nal)
                break
        if fps:
            break
    _fill_times(frames, fps or 20.0)
    # Normalise time to the first frame.  Unwrap PTS modulo 2^33.
    if normalize:
        first = frames[0]['pts']
        for frame in frames:
            frame['pts'] -= first
    return frames, fps or 20.0


def _fill_times(frames, fps):
    mask = (1 << 33)-1
    span = (1 << 32)
    offset = 0
    previous = None
    for frame in frames:
        raw = frame['pts']
        if raw is None:
            continue
        raw &= mask
        if previous is not None:
            diff = raw-previous
            if diff < -span:
                offset += 1 << 33
            elif diff > span:
                offset -= 1 << 33
        previous = raw
        frame['pts'] = raw+offset
    known = [(i, f['pts']) for i, f in enumerate(frames) if f['pts'] is not None]
    if len(known) >= 2:
        deltas = []
        for (i1, p1), (i2, p2) in zip(known, known[1:]):
            if i2 > i1 and p2 > p1:
                deltas.append((p2-p1)/(i2-i1))
        deltas.sort()
        delta = deltas[len(deltas)//2] if deltas else 90000/fps
        # Fill leading, internal and trailing gaps linearly.
        if known[0][0] > 0:
            for i in range(known[0][0]):
                frames[i]['pts'] = round(known[0][1]-(known[0][0]-i)*delta)
        for (i1, p1), (i2, p2) in zip(known, known[1:]):
            for i in range(i1+1, i2):
                frames[i]['pts'] = round(p1+(p2-p1)*(i-i1)/(i2-i1))
        if known[-1][0]+1 < len(frames):
            for i in range(known[-1][0]+1, len(frames)):
                frames[i]['pts'] = round(known[-1][1]+(i-known[-1][0])*delta)
    elif len(known) == 1:
        i0, p0 = known[0]
        delta = 90000/fps
        for i in range(len(frames)):
            frames[i]['pts'] = round(p0+(i-i0)*delta)
    else:
        delta = 90000/fps
        for i in range(len(frames)):
            frames[i]['pts'] = round(i*delta)
    for frame in frames:
        frame['pts'] = int(frame['pts'])


def _analyze(video, audio, codec):
    frames, fps = _parse_video(video)
    keys = [i for i, frame in enumerate(frames) if frame['key']]
    if not keys or keys[0] != 0:
        # The camera starts each chunk at a keyframe, but tolerate a stray
        # prefix packet by treating the first frame as the start.
        keys = [0]+[i for i in keys if i != 0]
    if len(frames) >= 2:
        last_delta = frames[-1]['pts']-frames[-2]['pts']
        if last_delta <= 0:
            last_delta = round(90000/fps)
    else:
        last_delta = round(90000/fps)
    total_ticks = max(frames[-1]['pts']+last_delta, frames[-1]['pts']+1)
    if len(keys) > 1:
        gop_ticks = max(1, frames[keys[1]]['pts']-frames[keys[0]]['pts'])
    else:
        gop_ticks = total_ticks
    first_hash = frames[keys[0]]['hash']
    last_hash = frames[keys[-1]]['hash']
    return dict(frames=frames, key_indices=keys, gop_ticks=gop_ticks,
                total_ticks=total_ticks, first_hash=first_hash, last_hash=last_hash, fps=fps)


def _make_ts(frames, pts_list):
    """Wrap cleaned Annex-B access units into a small, valid MPEG-TS stream."""
    video_pid, pmt_pid = 0x100, 0x1000
    pat_body = bytes([0x00, 0xb0, 0x0d, 0x00, 0x01, 0xc1, 0x00, 0x00, 0x00, 0x01,
                      0xe0 | ((pmt_pid >> 8) & 0x1f), pmt_pid & 0xff])
    pat = bytes([0x00])+pat_body+struct.pack('>I', _crc32_mpeg(pat_body))
    pmt_body = bytes([0x00, 0x01, 0xc1, 0x00, 0x00,
                      0xe0 | ((video_pid >> 8) & 0x1f), video_pid & 0xff, 0xf0, 0x00,
                      0x1b, 0xe0 | ((video_pid >> 8) & 0x1f), video_pid & 0xff, 0xf0, 0x00])
    sec_len = len(pmt_body)+4
    pmt_head = bytes([0x02, 0xb0 | ((sec_len >> 8) & 0x0f), sec_len & 0xff])
    pmt_section = pmt_head+pmt_body
    pmt = bytes([0x00])+pmt_section+struct.pack('>I', _crc32_mpeg(pmt_section))

    def psi(pid, section):
        payload = section+b'\xff'*(184-len(section))
        return bytes([0x47, 0x40 | ((pid >> 8) & 0x1f), pid & 0xff, 0x10])+payload

    packets = [psi(0, pat), psi(pmt_pid, pmt)]
    cc = 0
    for frame, pts in zip(frames, pts_list):
        payload = frame['clean']
        plen = len(payload)+8
        length_field = 0 if plen > 65535 else plen
        pts = int(pts) & _MASK33
        pbytes = bytes([
            0x21 | (((pts >> 30) & 7) << 1),
            (pts >> 22) & 0xff,
            0x01 | (((pts >> 15) & 0x7f) << 1),
            (pts >> 7) & 0xff,
            0x01 | ((pts & 0x7f) << 1)])
        pes = (bytes([0, 0, 1, 0xe0, (length_field >> 8) & 0xff, length_field & 0xff,
                      0x80, 0x80, 0x05])+pbytes+payload)
        pos = 0
        first = True
        while pos < len(pes):
            take = min(184, len(pes)-pos)
            piece = pes[pos:pos+take]
            pos += take
            pusi = 0x40 if first else 0
            if take == 184:
                packets.append(bytes([0x47, pusi | ((video_pid >> 8) & 0x1f), video_pid & 0xff,
                                      0x10 | cc])+piece)
            else:
                skip = 184-take
                af = bytes([skip-1])+(bytes([0x00])+bytes(skip-2) if skip >= 2 else b'')
                packets.append(bytes([0x47, pusi | ((video_pid >> 8) & 0x1f), video_pid & 0xff,
                                      0x30 | cc])+af+piece)
            cc = (cc+1) & 15
            first = False
    return b''.join(packets)


MAX_KNOWN = 1000  # join details kept for neighbouring segments


class Media:
    def __init__(self, camera, cache):
        self.camera, self.cache = camera, cache
        self.guard = threading.Lock()
        self.flights = {}
        # Keyframe boundary identities allow exact trimming between independently
        # fetched chunks, in whichever order they are built.
        self.meta_lock = threading.Lock()
        self._chunk_by_start = {}
        self._chunk_by_end = {}
        self._seg_by_start = {}
        self._seg_by_end = {}

    def _once(self, name, build):
        """Cached file, building it at most once however many callers ask."""
        while True:
            handle = self.cache.open(name)
            if handle:
                return handle
            with self.guard:
                flight = self.flights.get(name)
                if flight is None:
                    mine = self.flights[name] = [threading.Event(), None]
            if flight is None:
                try:
                    return build()
                except CameraError as exc:
                    mine[1] = exc
                    raise
                finally:
                    with self.guard:
                        del self.flights[name]
                    mine[0].set()
            if not flight[0].wait(85):
                raise CameraError('busy', 'timed out waiting for another viewer')
            if flight[1] is not None:
                raise flight[1]

    def seek(self):
        """A new viewer seek supersedes any playback download still running."""
        cancel = getattr(self.camera, 'cancel_playback', None)
        if cancel is not None:
            cancel()

    def segment(self, piece, priority=PLAY):
        name = f'{piece.start}-{piece.length}.ts'

        def build():
            video, audio, codec = self.camera.clip(piece.start, piece.start+piece.length, priority)
            analysis = _analyze(video, audio, codec)
            frames = analysis['frames']
            keys = analysis['key_indices']
            end_nominal = piece.start+piece.length
            length_ticks = round(piece.length*90000)
            with self.meta_lock:
                prev = self._chunk_by_end.get(piece.start)
                nxt = self._chunk_by_start.get(end_nominal)
                start_idx = 0
                if prev is not None and prev['full'] and prev['last_hash'] == analysis['first_hash']:
                    if len(keys) > 1:
                        start_idx = keys[1]
                end_idx = len(frames)
                if nxt is not None:
                    drop_final = nxt['first_hash'] == analysis['last_hash']
                else:
                    diff = analysis['total_ticks']-length_ticks
                    ambiguous = 0 <= diff < analysis['gop_ticks']
                    drop_final = not ambiguous
                if drop_final and len(keys) > 1:
                    end_idx = keys[-1]
                if end_idx <= start_idx:
                    start_idx, end_idx = 0, len(frames)
                end_ticks_rel = frames[end_idx]['pts'] if end_idx < len(frames) else analysis['total_ticks']
                duration_ticks = end_ticks_rel-frames[start_idx]['pts']
                anchor = round((piece.start % 86400)*90000)
                prev_seg = self._seg_by_end.get(piece.start)
                next_seg = self._seg_by_start.get(end_nominal)
                if piece.start % 86400 == 0:
                    start_ticks = anchor
                elif prev_seg is not None:
                    start_ticks = prev_seg['end_ticks']
                elif next_seg is not None and next_seg['start_ticks']-duration_ticks >= 0:
                    start_ticks = next_seg['start_ticks']-duration_ticks
                else:
                    start_ticks = anchor
                end_ticks = start_ticks+duration_ticks
                chunk_meta = dict(first_hash=analysis['first_hash'], last_hash=analysis['last_hash'],
                                  full=(end_idx == len(frames)))
                seg_meta = dict(start_ticks=start_ticks, end_ticks=end_ticks,
                                duration_ticks=duration_ticks, first_hash=chunk_meta['first_hash'],
                                last_hash=chunk_meta['last_hash'])
                self._chunk_by_start[piece.start] = chunk_meta
                self._chunk_by_end[end_nominal] = chunk_meta
                self._seg_by_start[piece.start] = seg_meta
                self._seg_by_end[end_nominal] = seg_meta
                for known in (self._chunk_by_start, self._chunk_by_end, self._seg_by_start, self._seg_by_end):
                    while len(known) > MAX_KNOWN:
                        del known[next(iter(known))]  # the oldest
                trim = (start_idx, end_idx)
            with self.cache.work() as tmp:
                self._mux(tmp, piece, video, audio, codec, analysis=analysis,
                          trim=trim, start_ticks=start_ticks)
                return self.cache.put(tmp+'/out.ts', name)
        return self._once(name, build)

    def _mux(self, tmp, piece, video, audio, codec, analysis=None, trim=None, start_ticks=None):
        if analysis is None:
            analysis = _analyze(video, audio, codec)
        frames = analysis['frames']
        keys = analysis['key_indices']
        if trim is None:
            end = keys[-1] if len(keys) > 1 else len(frames)
            trim = (0, end)
        start_idx, end_idx = trim
        if start_ticks is None:
            start_ticks = round((piece.start % 86400)*90000)
        kept = frames[start_idx:end_idx]
        first_pts = frames[start_idx]['pts']
        pts_list = [frame['pts']-first_pts for frame in kept]
        if end_idx < len(frames):
            end_time = frames[end_idx]['pts']
        else:
            end_time = analysis['total_ticks']
        duration_ticks = end_time-first_pts
        clean = _make_ts(kept, pts_list)
        with open(tmp+'/in.ts', 'wb') as f:
            f.write(clean)
        audio_slice = b''
        rate = None
        if audio:
            total_duration = analysis['total_ticks']/90000
            rate = min((8000, 16000), key=lambda r: abs(len(audio)/r-total_duration))
            a0 = round((first_pts/90000)*rate)
            a1 = a0+round((duration_ticks/90000)*rate)
            audio_slice = audio[max(0, a0):max(0, a1)]
        command = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-threads', '1',
                   '-f', 'mpegts', '-i', tmp+'/in.ts']
        if audio_slice:
            with open(tmp+'/in.raw', 'wb') as f:
                f.write(audio_slice)
            command += ['-f', codec, '-ar', str(rate), '-ac', '1', '-i', tmp+'/in.raw']
        command += ['-map', '0:v:0', '-c:v', 'copy',
                    # Browsers reject the camera's SEI; it is already stripped from in.ts.
                    '-bsf:v', 'filter_units=remove_types=6']
        if audio_slice:
            command += ['-map', '1:a:0', '-c:a', 'aac', '-b:a', '48k', '-ar', '16000']
        command += ['-output_ts_offset', f'{start_ticks/90000:.6f}',
                    '-muxdelay', '0', '-muxpreload', '0', '-f', 'mpegts', tmp+'/out.ts']
        try:
            subprocess.run(command, check=True, timeout=30, capture_output=True)
        except subprocess.CalledProcessError as exc:
            log.error('ffmpeg failed for %s: %s', piece, exc.stderr[-400:].decode(errors='replace'))
            raise CameraError('api', 'could not convert the clip') from None
        except subprocess.TimeoutExpired:
            raise CameraError('api', 'converting the clip timed out') from None

    def thumbnail(self, start):
        name = f'{start}.jpg'

        def build():
            image = self.camera.thumbnail(start)
            with self.cache.work() as tmp:
                with open(tmp+'/t.jpg', 'wb') as f:
                    f.write(image)
                return self.cache.put(tmp+'/t.jpg', name)
        return self._once(name, build)

    def export(self, pieces, priority):
        """Yield an MP4 without ever storing it. The first segment is fetched
        before returning, so a camera failure can still become an error page."""
        first = self.segment(pieces[0], priority)
        return self._export(first, pieces, priority)

    def _export(self, first, pieces, priority):
        process = None
        failure = []

        def feed():
            try:
                handle = first
                for index, _ in enumerate(pieces):
                    if index:
                        handle = self.segment(pieces[index], priority)
                    with handle:
                        while block := handle.read(65536):
                            process.stdin.write(block)
            except BrokenPipeError:
                pass
            except Exception as exc:
                failure.append(exc)
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass
        try:
            process = subprocess.Popen(
                ['ffmpeg', '-loglevel', 'error', '-f', 'mpegts', '-i', 'pipe:0', '-c', 'copy',
                 '-bsf:a', 'aac_adtstoasc', '-movflags', 'frag_keyframe+empty_moov+default_base_moof',
                 '-f', 'mp4', 'pipe:1'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            threading.Thread(target=feed, name='export', daemon=True).start()
            while block := process.stdout.read1(65536):
                yield block
            if failure or process.wait(10):
                # Aborting mid-response makes the browser report a failed download.
                raise RuntimeError(f'export failed: {failure or process.returncode}')
        finally:
            if process:
                process.kill()
                process.wait()
                process.stdout.close()


def contains(pieces, start, length):
    index = bisect.bisect_left(pieces, Piece(start, length))
    return index < len(pieces) and pieces[index] == Piece(start, length)
