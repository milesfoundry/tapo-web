"""Live HLS previews, shared per quality.

One long-running ffmpeg per active quality turns the camera's live preview
(video H.264 in MPEG-TS, raw G.711 audio on the side) into a short rolling HLS
window. A preview starts on the first request for a quality, is shared by every
viewer of it, and stops a short while after the last playlist/segment request.

The camera connection is borrowed through Camera's single shared login — never
a new login, never the download MediaSlot, and the control lock is released
before streaming starts. Video is fed to ffmpeg on stdin and audio on a second
socket passed as `pipe:N`; both are queued without waiting, up to a fixed cap,
so a full pipe can never stall the camera's loop.
"""
import asyncio
import collections
import concurrent.futures
import json
import logging
from pathlib import Path
import shutil
import socket
import threading
import time

from service import BUSY_CODES, CameraError

log = logging.getLogger('tapo.live')

SEGMENT_PATTERN = 'seg%d.ts'
AUDIO_RATE = 16000      # measured on the C120's live G.711 audio
AUDIO_WAIT = 1.5        # the camera sends some video before the first audio
MAX_HELD = 2 * 1024 ** 2
CLOSED = object()       # subscriber sentinel: the response must end
# ISO BMFF sample flags: bit 16 marks a non-sync (non-key) sample.
NON_SYNC = 0x00010000


# -- Fragmented MP4 parsing ---------------------------------------------------

def iter_boxes(data, start=0, end=None):
    """Yield (type, payload, raw) for complete ISO BMFF boxes in data[start:end]."""
    if end is None:
        end = len(data)
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos:pos + 4], 'big')
        kind = bytes(data[pos + 4:pos + 8])
        header = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(data[pos + 8:pos + 16], 'big')
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield kind, bytes(data[pos + header:pos + size]), bytes(data[pos:pos + size])
        pos += size


def _avcc_in_stsd(payload):
    # stsd is a FullBox: version/flags (4) then entry_count (4).
    for kind, body, _ in iter_boxes(payload, 8):
        if kind not in (b'avc1', b'avc3', b'avc4'):
            continue
        # VisualSampleEntry has 78 fixed bytes before its child boxes.
        for child, child_body, _ in iter_boxes(body, 78):
            if child == b'avcC':
                return child_body
    return None


def parse_init(data):
    """Extract video track IDs, audio presence and the H.264 codec string."""
    video_tracks = set()
    has_audio = False
    avcc = None
    for kind, moov, _ in iter_boxes(data):
        if kind != b'moov':
            continue
        for kind, trak, _ in iter_boxes(moov):
            if kind != b'trak':
                continue
            track_id = None
            handler = None
            track_avcc = None
            for kind, box, _ in iter_boxes(trak):
                if kind == b'tkhd' and len(box) >= 24:
                    version = box[0]
                    offset = 20 if version == 1 else 12
                    if len(box) >= offset + 4:
                        track_id = int.from_bytes(box[offset:offset + 4], 'big')
                elif kind == b'mdia':
                    for kind, mbox, _ in iter_boxes(box):
                        if kind == b'hdlr' and len(mbox) >= 12:
                            handler = mbox[8:12]
                        elif kind == b'minf':
                            for kind, minf_box, _ in iter_boxes(mbox):
                                if kind != b'stbl':
                                    continue
                                for kind, stbl_box, _ in iter_boxes(minf_box):
                                    if kind == b'stsd':
                                        track_avcc = _avcc_in_stsd(stbl_box)
            if handler == b'vide':
                if track_id is not None:
                    video_tracks.add(track_id)
                if track_avcc and avcc is None:
                    avcc = track_avcc
            elif handler == b'soun':
                has_audio = True
    return dict(video_tracks=video_tracks, has_audio=has_audio, avcc=avcc)


def codec_string(init):
    """Content-Type codec list derived from the init segment's avcC."""
    info = parse_init(init)
    avcc = info['avcc']
    if not avcc or len(avcc) < 4:
        raise ValueError('init segment has no avcC')
    codecs = 'avc1.' + ''.join(f'{byte:02X}' for byte in avcc[1:4])
    if info['has_audio']:
        codecs += ',mp4a.40.2'
    return codecs


def _tfhd(payload):
    if len(payload) < 8:
        return None, None
    flags = int.from_bytes(payload[1:4], 'big')
    track_id = int.from_bytes(payload[4:8], 'big')
    pos = 8
    if flags & 0x000001:
        pos += 8
    if flags & 0x000002:
        pos += 4
    if flags & 0x000008:
        pos += 4
    if flags & 0x000010:
        pos += 4
    default_flags = None
    if flags & 0x000020 and pos + 4 <= len(payload):
        default_flags = int.from_bytes(payload[pos:pos + 4], 'big')
    return track_id, default_flags


def _trun_has_sync(payload, default_flags):
    if len(payload) < 8:
        return False
    flags = int.from_bytes(payload[1:4], 'big')
    count = int.from_bytes(payload[4:8], 'big')
    pos = 8
    if flags & 0x000001:
        pos += 4
    first = None
    if flags & 0x000004:
        if pos + 4 > len(payload):
            return False
        first = int.from_bytes(payload[pos:pos + 4], 'big')
        pos += 4
    for index in range(count):
        sample_flags = default_flags if default_flags is not None else 0
        if flags & 0x000100:
            pos += 4
        if flags & 0x000200:
            pos += 4
        if flags & 0x000400:
            if pos + 4 > len(payload):
                return False
            sample_flags = int.from_bytes(payload[pos:pos + 4], 'big')
            pos += 4
        if flags & 0x000800:
            pos += 4
        if pos > len(payload):
            return False
        if index == 0 and first is not None:
            sample_flags = first
        if (sample_flags & NON_SYNC) == 0:
            return True
    return False


def fragment_has_video_keyframe(data, video_tracks):
    """True when a moof carries a sync video sample (audio does not count)."""
    for kind, moof, _ in iter_boxes(data):
        if kind != b'moof':
            continue
        for kind, traf, _ in iter_boxes(moof):
            if kind != b'traf':
                continue
            track_id = None
            default_flags = None
            truns = []
            for kind, box, _ in iter_boxes(traf):
                if kind == b'tfhd':
                    track_id, default_flags = _tfhd(box)
                elif kind == b'trun':
                    truns.append(box)
            if track_id is None or track_id not in video_tracks:
                continue
            if any(_trun_has_sync(trun, default_flags) for trun in truns):
                return True
    return False


class Mp4Stream:
    """Incremental top-level box splitter for the live fragmented MP4."""

    MAX_BOX = 64 * 1024 ** 2

    def __init__(self):
        self.buffer = bytearray()
        self.init_segment = None
        self.info = dict(video_tracks=set(), has_audio=False, avcc=None)
        self.codecs = None
        self.init_parts = []
        self.pending_moof = None

    def feed(self, chunk):
        self.buffer.extend(chunk)
        events = []
        while len(self.buffer) >= 8:
            size = int.from_bytes(self.buffer[0:4], 'big')
            kind = bytes(self.buffer[4:8])
            header = 8
            if size == 1:
                if len(self.buffer) < 16:
                    break
                size = int.from_bytes(self.buffer[8:16], 'big')
                header = 16
            elif size == 0:
                raise ValueError('unexpected open-ended MP4 box')
            if size < header or size > self.MAX_BOX:
                raise ValueError(f'invalid MP4 box size {size}')
            if len(self.buffer) < size:
                break
            raw = bytes(self.buffer[:size])
            del self.buffer[:size]
            if self.init_segment is None:
                if kind in (b'ftyp', b'moov', b'free'):
                    self.init_parts.append(raw)
                    if kind == b'moov':
                        init = b''.join(self.init_parts)
                        self.init_parts = []
                        self.info = parse_init(init)
                        self.codecs = codec_string(init)
                        self.init_segment = init
                        events.append(('init', init, False))
                continue
            if kind == b'moof':
                self.pending_moof = raw
            elif kind == b'mdat' and self.pending_moof is not None:
                fragment = self.pending_moof + raw
                self.pending_moof = None
                key = fragment_has_video_keyframe(
                    fragment, self.info['video_tracks'])
                events.append(('fragment', fragment, key))
        return events


class _Subscriber:
    """One live response: a bounded queue that never blocks the producer."""

    def __init__(self, stream, init, initial, codecs,
                 max_bytes, max_fragments):
        self.stream = stream
        self.init = init
        self.initial = initial
        self.codecs = codecs
        self.max_bytes = max_bytes
        self.max_fragments = max_fragments
        self.queue = collections.deque()
        self.bytes = 0
        self.closed = False
        self.dropped = False
        self.cond = threading.Condition()

    def offer(self, fragment):
        with self.cond:
            if self.closed:
                return False
            if len(self.queue) >= self.max_fragments \
                    or self.bytes + len(fragment) > self.max_bytes:
                self.closed = True
                self.dropped = True
                self.queue.clear()
                self.bytes = 0
                self.cond.notify_all()
                return False
            self.queue.append(fragment)
            self.bytes += len(fragment)
            self.cond.notify_all()
            return True

    def close(self):
        with self.cond:
            if self.closed:
                self.queue.clear()
                self.bytes = 0
                return
            self.closed = True
            self.queue.clear()
            self.bytes = 0
            self.cond.notify_all()

    def get(self, timeout):
        with self.cond:
            if not self.queue and not self.closed:
                self.cond.wait(timeout)
            if self.queue:
                fragment = self.queue.popleft()
                self.bytes -= len(fragment)
                return fragment
            if self.closed:
                return CLOSED
            return None


class Live:
    """At most one preview stream per quality ('sd', 'hd')."""

    IDLE_TIMEOUT = 20.0           # stop this long after the last request
    FIRST_SEGMENT_TIMEOUT = 12.0  # playlist wait for the first segment
    BACKOFF_BASE = 1.0            # reconnect back-off, seconds
    BACKOFF_MAX = 30.0
    MAX_BYTES = 24 * 1024 ** 2    # hard cap on live files
    SEGMENT_TIME = 2.0            # target HLS segment length (s)
    SEGMENT_COUNT = 6             # playlist window
    STALL_TIMEOUT = 7.0           # camera no-data timeout
    POLL = 1.0                    # idle monitor poll, seconds
    MAX_SUBSCRIBERS = 4           # concurrent SD fMP4 responses
    GOP_BYTES = 8 * 1024 ** 2     # bound on cached fragments since keyframe
    SUBSCRIBER_BYTES = 2 * 1024 ** 2
    SUBSCRIBER_FRAGMENTS = 128    # about 6 s of 20 fps video

    def __init__(self, camera, root, **overrides):
        self.camera = camera
        self.root = Path(root)
        for name, value in overrides.items():
            setattr(self, name, value)
        self.lock = threading.Lock()
        self.streams = {}
        self.stop = threading.Event()
        # Nothing survives a restart; live files are re-created on demand.
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, mode=0o700)

    def _stream(self, quality):
        with self.lock:
            stream = self.streams.get(quality)
            if stream is None:
                stream = self.streams[quality] = _Stream(self, quality)
                stream.monitor = threading.Thread(
                    target=stream._monitor, name=f'live-{quality}', daemon=True)
                stream.monitor.start()
            return stream

    def touch(self, quality):
        """Mark a quality watched and return its stream (creating if needed)."""
        return self._stream(quality).touch()

    def status(self):
        with self.lock:
            pairs = sorted(self.streams.items())
        return {quality: stream.snapshot() for quality, stream in pairs}

    def close(self):
        self.stop.set()
        with self.lock:
            streams = list(self.streams.values())
        for stream in streams:
            stream.request_stop()
        for stream in streams:
            stream.join(3)
        shutil.rmtree(self.root, ignore_errors=True)


class _Stream:
    def __init__(self, live, quality):
        self.live = live
        self.quality = quality
        self.dir = live.root / quality
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.monitor = None
        self.stop_event = threading.Event()
        self.gen = 0
        self.state = 'idle'       # idle|starting|live|reconnecting|error
        self.error = None
        self.watching = False
        self.last_used = 0.0
        self.number = 0           # first segment number not used yet
        self.halt = False         # hard stop (size cap) until a fresh request
        self.halt_since = 0.0
        self.size_over = False
        self.future = None
        self.last_stderr = ''
        self.wake = threading.Event()
        # Fragmented MP4 for low-latency SD responses (state is per producer).
        self.init_segment = None
        self.codecs = None
        self.gop = []             # fragments since the last video keyframe
        self.gop_bytes = 0
        self.subscribers = set()
        self.pending = 0          # subscribers waiting for init/keyframe
        self.dropped = 0

    # -- small lock helpers ---------------------------------------------------

    def _set(self, **fields):
        with self.lock:
            for name, value in fields.items():
                setattr(self, name, value)
            self.cond.notify_all()

    def _mark_live(self):
        with self.lock:
            self.state = 'live'
            self.error = None
            self.cond.notify_all()

    def snapshot(self):
        with self.lock:
            return dict(quality=self.quality, state=self.state, error=self.error,
                        watching=self.watching, size_over=self.size_over)

    # -- lifecycle ------------------------------------------------------------

    def touch(self):
        with self.lock:
            had_error = self.error is not None
            self.last_used = time.monotonic()
            self.watching = True
            self.halt = False
            self.size_over = False
            self.error = None
        if had_error:
            self.wake.set()
        return self

    def request_stop(self):
        self.stop_event.set()
        loop = self.live.camera.loop
        with self.lock:
            future = self.future
        self._reset_media()
        if future is not None and not future.done():
            try:
                loop.call_soon_threadsafe(future.cancel)
            except RuntimeError:
                pass

    def join(self, timeout):
        if self.monitor is not None:
            self.monitor.join(timeout)

    def _wipe(self):
        self._reset_media()
        used = [int(path.stem[3:]) for path in self.dir.glob('seg*.ts')]
        self.number = max([self.number, *(number + 1 for number in used)])
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, mode=0o700)

    # -- low-latency SD subscribers -------------------------------------------

    def _reset_media(self):
        """End every SD response and drop the current init/GOP cache."""
        with self.lock:
            self.init_segment = None
            self.codecs = None
            self.gop = []
            self.gop_bytes = 0
            subscribers = list(self.subscribers)
            self.subscribers.clear()
            self.cond.notify_all()
        for subscriber in subscribers:
            subscriber.close()

    def _close_subscribers_locked(self):
        subscribers = list(self.subscribers)
        self.subscribers.clear()
        self.cond.notify_all()
        return subscribers

    def keepalive(self):
        """A connected SD subscriber keeps the shared stream alive."""
        with self.lock:
            self.last_used = time.monotonic()
            self.watching = True

    def subscribe(self, timeout):
        """Reserve a bounded response starting at init + the cached GOP.

        Returns (subscriber, None) or (None, error) where error is a code such
        as 'full', 'timeout', 'idle' or a camera error code.
        """
        deadline = time.monotonic() + timeout
        registered = False
        with self.cond:
            if len(self.subscribers) + self.pending >= self.live.MAX_SUBSCRIBERS:
                return None, 'full'
            self.pending += 1
            try:
                while True:
                    if self.stop_event.is_set():
                        return None, 'idle'
                    if self.init_segment is not None and self.gop:
                        subscriber = _Subscriber(
                            self, self.init_segment, list(self.gop),
                            self.codecs, self.live.SUBSCRIBER_BYTES,
                            self.live.SUBSCRIBER_FRAGMENTS)
                        self.subscribers.add(subscriber)
                        self.last_used = time.monotonic()
                        self.watching = True
                        self.pending -= 1
                        registered = True
                        return subscriber, None
                    if not self.watching:
                        return None, 'idle'
                    if self.error:
                        return None, self.error
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None, 'timeout'
                    self.cond.wait(min(0.05, remaining))
            finally:
                if not registered:
                    self.pending -= 1

    def release(self, subscriber):
        with self.lock:
            self.subscribers.discard(subscriber)
            self.cond.notify_all()
        subscriber.close()

    def _consume_mp4(self, events):
        for kind, payload, is_key in events:
            if kind == 'init':
                with self.lock:
                    self.init_segment = payload
                    self.codecs = codec_string(payload)
                    self.gop = []
                    self.gop_bytes = 0
                    subscribers = self._close_subscribers_locked()
                for subscriber in subscribers:
                    subscriber.close()
                continue
            self._deliver(payload, is_key)

    def _deliver(self, fragment, is_key):
        with self.lock:
            if self.init_segment is None:
                return
            if is_key:
                self.gop = [fragment]
                self.gop_bytes = len(fragment)
            elif self.gop:
                self.gop.append(fragment)
                self.gop_bytes += len(fragment)
            if self.gop_bytes > self.live.GOP_BYTES:
                # A GOP bigger than the cap cannot be served from a keyframe;
                # wait for the next keyframe instead of growing without bound.
                self.gop = []
                self.gop_bytes = 0
            subscribers = list(self.subscribers)
            for subscriber in subscribers:
                if not subscriber.offer(fragment):
                    self.subscribers.discard(subscriber)
                    self.dropped += 1
            self.cond.notify_all()

    def _recent(self):
        with self.lock:
            watching = self.watching
            last = self.last_used
        return watching and time.monotonic() - last < self.live.IDLE_TIMEOUT

    # -- monitor thread -------------------------------------------------------

    def _monitor(self):
        backoff = self.live.BACKOFF_BASE
        try:
            while not self.stop_event.is_set():
                # A hard stop (size cap) stays down until a fresh request clears it.
                if self._halted():
                    self._set(state='error', error='api')
                    if self.stop_event.wait(self.live.POLL):
                        break
                    continue
                if not self._recent():
                    with self.lock:
                        transitioning = self.state != 'idle'
                    self._set(state='idle', error=None)
                    backoff = self.live.BACKOFF_BASE
                    if transitioning:
                        self._wipe()
                    if self.stop_event.wait(self.live.POLL):
                        break
                    continue
                with self.lock:
                    self.gen += 1
                    gen = self.gen
                    self.state = 'starting'
                    self.size_over = False
                    self.error = None
                    self.wake.clear()
                self._wipe()
                error = self._run_once(gen)
                if self.stop_event.is_set():
                    break
                if self.size_over:
                    self._set(state='error', error='api')
                    self._wipe()
                    with self.lock:
                        self.halt = True
                        self.halt_since = self.last_used
                    continue
                if not self._recent():
                    continue
                if getattr(error, 'ended', False):
                    self._set(state='reconnecting', error=None)
                else:
                    self._set(state='reconnecting', error=self._code(error))
                self._sleep(backoff)
                backoff = min(self.live.BACKOFF_MAX, backoff * 2)
        finally:
            self._wipe()
            self._set(state='idle')

    def _halted(self):
        with self.lock:
            return self.halt

    @staticmethod
    def _code(error):
        if isinstance(error, CameraError):
            return error.code
        return 'offline'

    def _sleep(self, seconds):
        deadline = time.monotonic() + seconds
        while not self.stop_event.is_set() and not self._halted() \
                and self._recent() and time.monotonic() < deadline:
            if self.wake.wait(min(0.2, deadline - time.monotonic())):
                self.wake.clear()
                break

    def _run_once(self, gen):
        loop = self.live.camera.loop
        finished = threading.Event()

        async def produce():
            try:
                await self._produce(gen)
            finally:
                finished.set()

        future = asyncio.run_coroutine_threadsafe(produce(), loop)
        with self.lock:
            self.future = future
        try:
            future.result()
            return None
        except concurrent.futures.CancelledError:
            finished.wait(3)  # ffmpeg must be gone before its files are wiped
            return None
        except CameraError as exc:
            return exc
        except Exception as exc:  # never let the monitor thread die
            log.warning('live %s producer failed: %s', self.quality, exc)
            return CameraError('offline', str(exc)[:200])
        finally:
            with self.lock:
                if self.future is future:
                    self.future = None

    # -- async producer -------------------------------------------------------

    async def _produce(self, gen):
        from pytapo.media_stream._utils import StreamType

        loop = asyncio.get_running_loop()
        proc = None
        stderr_task = None
        stdout_task = None
        parts = None
        rsock = wsock = sound = None
        completed = False
        try:
            client = await asyncio.to_thread(self.live.camera.connect)
            session = await asyncio.to_thread(client.getMediaSession, StreamType.Stream)
            try:
                session.set_window_size(50)
            except Exception:
                pass
            request = json.dumps({'type': 'request', 'seq': 1, 'params': {
                'preview': {'audio': ['default'], 'channels': [0],
                            'resolutions': ['VGA' if self.quality == 'sd' else 'HD']},
                'method': 'get'}})
            async with session:
                parts = session.transceive(request, no_data_timeout=self.live.STALL_TIMEOUT)
                part = await asyncio.wait_for(parts.__anext__(),
                                              self.live.FIRST_SEGMENT_TIMEOUT)
                codec = None
                while part.mimetype == 'application/json':
                    self._check_json(part)
                    part = await asyncio.wait_for(parts.__anext__(),
                                                  self.live.FIRST_SEGMENT_TIMEOUT)
                if part.mimetype != 'video/mp2t':
                    raise CameraError('api', 'camera sent no preview video')
                held, size, started = [part], len(part.plaintext or b''), loop.time()
                while not part.audioPayload and size < MAX_HELD \
                        and loop.time() - started < AUDIO_WAIT:
                    part = await parts.__anext__()
                    held.append(part)
                    size += len(part.plaintext or b'')
                if part.audioPayload:
                    codec = 'mulaw' if int(part.audioPayloadType or 0) == 0 else 'alaw'
                rsock, wsock = socket.socketpair() if codec else (None, None)
                if wsock is not None:
                    wsock.setblocking(False)
                proc = await self._spawn(codec, rsock)
                if wsock is not None:
                    sound, _ = await loop.create_connection(asyncio.Protocol, sock=wsock)
                stderr_task = asyncio.create_task(self._drain_stderr(proc))
                if self.quality == 'sd' and proc.stdout is not None:
                    stdout_task = asyncio.create_task(self._read_mp4(proc.stdout))
                self._mark_live()
                while held:
                    self._feed(proc, sound, held.pop(0))
                async for part in parts:
                    if self.stop_event.is_set() or self._idle():
                        return
                    self._feed(proc, sound, part)
            completed = True
        finally:
            # Any producer restart, stop or failure needs a fresh connection
            # for a new init segment, so end every SD response now.
            self._reset_media()
            if parts is not None:
                try:
                    await parts.aclose()
                except Exception:
                    pass
            if stdout_task is not None:
                stdout_task.cancel()
                try:
                    await stdout_task
                except BaseException:
                    pass
            if stderr_task is not None:
                stderr_task.cancel()
                try:
                    await stderr_task
                except BaseException:
                    pass
            if proc is not None:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    except Exception:
                        pass
                try:
                    await asyncio.shield(proc.wait())
                except BaseException:
                    pass
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
            if sound is not None:
                sound.abort()
            for sock in (wsock, rsock):
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
        if completed and not self.stop_event.is_set() and gen == self.gen:
            ended = CameraError('offline', 'camera preview stopped', 2)
            ended.ended = True
            raise ended

    def _idle(self):
        return time.monotonic() - self.last_used > self.live.IDLE_TIMEOUT

    async def _spawn(self, codec, rsock):
        command = ['-hide_banner', '-loglevel', 'error', '-nostdin',
                   '-threads', '1',
                   # The camera announces an audio track it never fills. Without
                   # these limits ffmpeg waits up to 90 s for it before writing.
                   '-probesize', '64000', '-analyzeduration', '500000',
                   '-f', 'mpegts', '-i', 'pipe:0']
        if codec:
            command += ['-probesize', '32', '-analyzeduration', '0',
                        '-f', codec, '-ar', str(AUDIO_RATE), '-ac', '1', '-i',
                        f'pipe:{rsock.fileno()}']
        # HD frames carry malformed vendor SEI units that Chromium refuses to decode.
        command += ['-map', '0:v:0', '-c:v', 'copy', '-bsf:v', 'filter_units=remove_types=6']
        if codec:
            command += ['-map', '1:a:0', '-c:a', 'aac', '-b:a', '48k', '-ar', '16000']
        flags = 'delete_segments+omit_endlist+independent_segments'
        if self.gen > 1:
            flags += '+discont_start'
        # The media sequence must keep rising across reconnects and restarts, or
        # players treat the new playlist as older than the one they already have.
        self.number = max(self.number + 1, int(time.time()))
        command += ['-f', 'hls', '-start_number', str(self.number), '-hls_time', f'{self.live.SEGMENT_TIME:g}',
                    '-hls_list_size', str(self.live.SEGMENT_COUNT),
                    '-hls_flags', flags,
                    '-hls_segment_filename', str(self.dir / SEGMENT_PATTERN),
                    str(self.dir / 'index.m3u8')]
        if self.quality == 'sd':
            # Same ffmpeg process and inputs, second output: one-frame
            # fragmented MP4 on stdout for low-latency SD playback. The HLS
            # output above stays as the fallback path.
            command += ['-map', '0:v:0', '-c:v', 'copy',
                        '-bsf:v', 'filter_units=remove_types=6']
            if codec:
                command += ['-map', '1:a:0', '-c:a', 'aac', '-b:a', '48k', '-ar', '16000']
            # frag_duration flush per frame (under the 50 ms frame interval)
            # without ffmpeg 6's frag_every_frame duplicate-timestamp bug.
            command += ['-movflags', 'empty_moov+default_base_moof',
                        '-frag_duration', '10000',
                        '-flush_packets', '1', '-max_interleave_delta', '0',
                        '-muxdelay', '0', '-f', 'mp4', 'pipe:1']
        pass_fds = (rsock.fileno(),) if codec else ()
        stdout = asyncio.subprocess.PIPE if self.quality == 'sd' else asyncio.subprocess.DEVNULL
        return await asyncio.create_subprocess_exec(
            'ffmpeg', *command,
            stdin=asyncio.subprocess.PIPE, stdout=stdout,
            stderr=asyncio.subprocess.PIPE, pass_fds=pass_fds)

    async def _read_mp4(self, stream):
        parser = Mp4Stream()
        try:
            while True:
                data = await stream.read(65536)
                if not data:
                    break
                self._consume_mp4(parser.feed(data))
        except asyncio.CancelledError:
            raise
        except (ValueError, ConnectionError, OSError) as exc:
            log.warning('live %s mp4 parse failed: %s', self.quality, exc)
        except Exception as exc:
            log.warning('live %s mp4 reader failed: %s', self.quality, exc)
        finally:
            # If ffmpeg's stdout closes while the camera feed is still alive,
            # existing responses must not hang waiting for more fragments.
            self._reset_media()

    def _feed(self, proc, sound, part):
        """Queue one part for ffmpeg without ever waiting for it.

        ffmpeg reads one input at a time while it opens them, so waiting for
        either pipe to drain could leave both sides waiting for each other.
        """
        if part.mimetype == 'video/mp2t':
            if proc.returncode is not None:
                raise CameraError('offline', 'ffmpeg stopped')
            if part.plaintext:
                self._check_size()
                proc.stdin.write(part.plaintext)
            if sound is not None and part.audioPayload:
                sound.write(part.audioPayload)
            for pipe in (proc.stdin.transport, sound):
                if pipe is not None and pipe.get_write_buffer_size() > MAX_HELD:
                    raise CameraError('offline', 'ffmpeg is not keeping up')
        elif part.mimetype == 'application/json':
            self._check_json(part)

    @staticmethod
    def _check_json(part):
        body = json.loads(part.plaintext).get('params') or {}
        error = body.get('error_code')
        if not error:
            return
        if error in BUSY_CODES:
            raise CameraError('busy', f'camera busy ({error})')
        raise CameraError('api', f'camera refused preview ({error})')

    def _check_size(self):
        try:
            total = sum(path.stat().st_size for path in self.dir.rglob('*') if path.is_file())
        except OSError:
            return
        if total > self.live.MAX_BYTES:
            self.size_over = True
            raise CameraError('api', 'live stream exceeded the size cap')

    async def _drain_stderr(self, proc):
        tail = []
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                tail.append(line)
                if len(tail) > 40:
                    del tail[:len(tail) - 40]
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        except Exception:
            pass
        finally:
            with self.lock:
                self.last_stderr = b''.join(tail).decode(errors='replace')

    # -- playlist serving -----------------------------------------------------

    def has_segment(self):
        try:
            return any(self.dir.glob('*.ts'))
        except OSError:
            return False

    def has_playlist(self):
        try:
            return self.has_segment() and (self.dir / 'index.m3u8').is_file()
        except OSError:
            return False

    def wait_for_media(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.has_playlist():
                return None
            with self.lock:
                state, error, watching = self.state, self.error, self.watching
            if not watching:
                return 'idle'
            if error:
                return error
            time.sleep(self.live.POLL)
        return 'timeout'

    def playlist(self):
        path = self.dir / 'index.m3u8'
        try:
            content = path.read_text(errors='replace')
        except OSError:
            raise CameraError('slow', 'live playlist is not ready', 2) from None
        return content
