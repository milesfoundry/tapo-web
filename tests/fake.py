"""Stub camera: real MPEG-TS and G.711, one download at a time, scriptable faults."""
import asyncio
import json
import os
import subprocess
import time

from flask import request
from pytapo.media_stream._utils import StreamType  # noqa: F401  warm import before short timeouts
from service import Camera, CameraError
import viewer

# Synthetic masters are sliced on keyframe boundaries, so overlapping chunks
# contain byte-identical IDR slice NAL units just like the real camera.
_TOTAL_GOPS = 36
_GOP_FRAMES = 40
_MASTERS = {}


_thumbs = {}


def thumbnail(seed=0):
    """A real, small JPEG so browsers can decode event cards."""
    if seed not in _thumbs:
        result = subprocess.run(
            ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
             f'testsrc=size=640x360:rate=1,hue=h={seed % 360}',
             '-frames:v', '1', '-c:v', 'mjpeg', '-q:v', '5', '-f', 'image2pipe', 'pipe:1'],
            check=True, capture_output=True)
        _thumbs[seed] = result.stdout
    return _thumbs[seed]


def clip(seconds, seed=0):
    """Old standalone clip helper, kept for callers that only need bytes."""
    video = bytearray(subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', f'testsrc=size=640x360:rate=20,hue=h={seed%360}',
         '-t', str(seconds), '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-bf', '0', '-g', '40', '-b:v', '1M',
         '-f', 'mpegts', 'pipe:1'], check=True, capture_output=True).stdout)
    audio = subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=440:r=8000',
                            '-t', str(seconds), '-f', 'alaw', 'pipe:1'], check=True, capture_output=True).stdout
    return bytes(video), audio


_PREVIEW_MASTER = None


def _preview_master():
    """A live preview master: H.264 640x360 20fps (keyframe every 56 frames) in
    MPEG-TS plus a matching raw G.711/A-law track, memoised once.

    Like the real camera, the TS announces an audio track that has no packets."""
    global _PREVIEW_MASTER
    if _PREVIEW_MASTER is not None:
        return _PREVIEW_MASTER
    fps = 20
    duration = 60.0
    frames = int(duration * fps)
    video = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', f'testsrc=size=640x360:rate={fps}',
         '-f', 'lavfi', '-i', 'sine=frequency=440', '-c:a', 'aac', '-t', str(duration), '-streamid', '1:257',
         '-frames:v', str(frames), '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
         '-bf', '0', '-g', '56', '-keyint_min', '56', '-sc_threshold', '0',
         '-x264-params', 'keyint=56:min-keyint=56:scenecut=0', '-b:v', '500k',
         '-f', 'mpegts', 'pipe:1'], check=True, capture_output=True).stdout
    video = b''.join(video[i:i+188] for i in range(0, len(video), 188)
                     if (video[i+1] & 0x1f) << 8 | video[i+2] != 257)
    audio = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=16000',
         '-t', str(duration), '-f', 'alaw', 'pipe:1'], check=True, capture_output=True).stdout
    _PREVIEW_MASTER = dict(video=video, audio=audio, duration=duration)
    return _PREVIEW_MASTER


def _strip_pts(ts):
    data = bytearray(ts)
    for i in range(0, len(data)-187, 188):
        if data[i] != 0x47:
            continue
        b1, b3 = data[i+1], data[i+3]
        if not (b1 & 0x40):
            continue
        afc = (b3 >> 4) & 3
        off = 4
        if afc in (2, 3):
            off += 1+data[i+4]
        if afc in (1, 3) and off+9 <= 188 and data[i+off:i+off+4] == b'\0\0\1\xe0':
            data[i+off+7] &= 0x3f
            n = data[i+off+8]
            if n:
                n = min(n, 188-(off+9))
                data[i+off+9:i+off+9+n] = b'\xff'*n
    return bytes(data)


def _master(mode):
    if mode in _MASTERS:
        return _MASTERS[mode]
    from media import _parse_video
    if mode == 'night':
        fps = 1000/70
        rate = '1000/70'
        frame_ticks = 6300
        duration = _TOTAL_GOPS*_GOP_FRAMES/14.285714285714286
    else:
        fps = 20.0
        rate = '20'
        frame_ticks = 4500
        duration = _TOTAL_GOPS*_GOP_FRAMES/fps
    total_frames = _TOTAL_GOPS*_GOP_FRAMES
    video = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
         f'testsrc2=size=160x90:rate={rate}', '-frames:v', str(total_frames),
         '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-bf', '0',
         '-g', str(_GOP_FRAMES), '-keyint_min', str(_GOP_FRAMES), '-sc_threshold', '0',
         '-x264-params', f'keyint={_GOP_FRAMES}:min-keyint={_GOP_FRAMES}:scenecut=0',
         '-b:v', '250k', '-f', 'mpegts', 'pipe:1'],
        check=True, capture_output=True).stdout
    frames, _ = _parse_video(video)
    keys = [i for i, f in enumerate(frames) if f['key']]
    if len(frames) != total_frames or keys != list(range(0, total_frames, _GOP_FRAMES)):
        # Fall back to a fixed key grid if x264 changed its GOP placement.
        for i, frame in enumerate(frames):
            frame['key'] = i % _GOP_FRAMES == 0
    audio = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=8000',
         '-t', f'{duration:.6f}', '-f', 'alaw', 'pipe:1'],
        check=True, capture_output=True).stdout
    master = dict(frames=frames, audio=audio, frame_ticks=frame_ticks, fps=fps,
                  gops=_TOTAL_GOPS, gop_frames=_GOP_FRAMES)
    _MASTERS[mode] = master
    return master


class Client:
    playerID = 'x'

    def __init__(self, camera):
        self.camera = camera
        self.closed = False

    def getUserID(self):
        self.check()
        if self.camera.employed:
            self.camera.employed -= 1
            raise Exception('Error: USER_ID_EMPLOYED, Response: {"method": "getUserID", "result": {}, "error_code": -71102}')
        return 1

    def getTimeCorrection(self): return 0
    def close(self): self.closed = True

    def check(self):
        if self.camera.stale:
            self.camera.stale = False
            raise ConnectionError('stale')
        if self.camera.down:
            raise ConnectionError('down')

    def getRecordings(self, day):
        self.check()
        self.getUserID()
        from camera import day_bounds
        a, b = day_bounds(day)
        b = min(b, int(time.time())-60)
        cutoff = self.camera.overwrites.get(day)
        if cutoff is None and '-' not in day:
            cutoff = self.camera.overwrites.get(f'{day[:4]}-{day[4:6]}-{day[6:]}')
        rows, t = [], a
        while t < b:
            stop = min(b, t+1800)
            if (t-a)//1800 != 5 and (cutoff is None or stop > cutoff):
                start = max(t, cutoff) if cutoff is not None else t
                rows.append({'r': {'startTime': start, 'endTime': stop, 'vedio_type': 1}})
            t += 1800
        return rows

    def getEvents(self, a, b):
        self.check()
        events = [{'start_time': a+3600*h+7, 'end_time': a+3600*h+71, 'alarm_type': 6, 'events_1': 32} for h in (1, 4, 6)]
        from camera import day_bounds
        for day, cutoff in self.camera.overwrites.items():
            day_start, day_stop = day_bounds(day.replace('-', ''))
            if a < day_stop and b > day_start:
                events = [row for row in events if row['start_time'] >= cutoff]
        return events

    def getRecordingsList(self, a, b): return [{'x': {'date': b}}]

    def getMediaSession(self, stream_type=None):
        return Session(self.camera)


class Part:
    __slots__ = ('mimetype', 'plaintext', 'audioPayload', 'audioPayloadType')

    def __init__(self, mimetype, plaintext, audio=None, audio_type=1):
        self.mimetype = mimetype
        self.plaintext = plaintext
        self.audioPayload = audio
        self.audioPayloadType = audio_type


class Session:
    def __init__(self, camera):
        self.camera = camera
        self.window = None
        self.closed = False

    def set_window_size(self, size):
        self.window = size

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    async def aclose(self):
        self.closed = True

    def transceive(self, data, no_data_timeout=6):
        params = json.loads(data)['params']
        if 'preview' in params:
            return self._preview_gen(params['preview'], no_data_timeout)
        payload = params['download']
        start = int(payload['start_time'])
        end = int(payload['end_time']) if 'end_time' in payload else None
        media_type = int(payload.get('media_type', 0))
        return self._gen(start, end, media_type, no_data_timeout)

    async def _preview_gen(self, preview, no_data_timeout):
        """Serve the scriptable live preview: JSON response first, then paced
        video/mp2t parts carrying G.711 audio, honouring the stall/drop/error
        knobs on the camera."""
        camera = self.camera
        if camera.preview_active >= camera.preview_max:
            raise CameraError('busy', 'too many previews')
        camera.preview_active += 1
        camera.preview_count += 1
        camera.preview_starts.append(time.monotonic())
        try:
            error = camera.preview_error
            yield Part('application/json', json.dumps({'params': {'error_code': error}}).encode())
            if error:
                return
            if camera.down:
                raise ConnectionError('down')
            if camera.preview_hang:
                camera.preview_hang -= 1
                try:
                    await asyncio.wait_for(asyncio.sleep(60), no_data_timeout)
                except asyncio.TimeoutError:
                    pass
                return
            master = await asyncio.to_thread(_preview_master)
            video, audio, duration = master['video'], master['audio'], master['duration']
            step = camera.preview_step or 32768
            n_chunks = (len(video) + step - 1) // step
            speed = camera.preview_speed or 1.0
            emitted = 0
            t0 = time.monotonic()
            for i in range(n_chunks):
                pos = i * step
                chunk = video[pos:pos + step]
                a0 = round(pos / len(video) * len(audio))
                a1 = round((pos + len(chunk)) / len(video) * len(audio))
                if i == 0:  # the real camera sends video before any audio
                    yield Part('video/mp2t', chunk, None, 8)
                    chunk = b''
                yield Part('video/mp2t', chunk, audio[a0:a1] or None, 8)
                emitted += 1
                if camera.down:
                    raise ConnectionError('down')
                if camera.preview_end:
                    return
                if camera.preview_drop and emitted >= camera.preview_drop:
                    camera.preview_drop -= 1
                    return
                if camera.preview_stall and emitted >= camera.preview_stall:
                    camera.preview_stall -= 1
                    try:
                        await asyncio.wait_for(asyncio.sleep(60), no_data_timeout)
                    except asyncio.TimeoutError:
                        pass
                    return
                want = t0 + ((i + 1) * step / len(video)) * duration / speed
                delta = want - time.monotonic()
                if delta > 0:
                    try:
                        await asyncio.wait_for(asyncio.sleep(delta), no_data_timeout)
                    except asyncio.TimeoutError:
                        return
        finally:
            camera.preview_active -= 1

    async def _gen(self, start, end, media_type, no_data_timeout):
        camera = self.camera
        assert camera.active == 0, 'two downloads at once'
        camera.active += 1
        try:
            if camera.delay:
                await asyncio.sleep(camera.delay)
            if camera.down:
                raise ConnectionError('down')
            if camera.busy:
                camera.busy -= 1
                raise CameraError('busy')
            if camera.hang:
                camera.hang -= 1
                await asyncio.sleep(60)
            if media_type == 2:
                yield Part('image/jpeg', thumbnail())
                return
            video, audio, _ = await asyncio.to_thread(camera._chunk, start, end)
            camera.fetched += 1
            size = camera.chunk_size
            pos = 0
            while pos < len(video):
                if camera.chunk_delay:
                    try:
                        await asyncio.wait_for(asyncio.sleep(camera.chunk_delay), timeout=no_data_timeout)
                    except asyncio.TimeoutError:
                        return
                if camera.stall_once and pos > 0:
                    camera.stall_once = False
                    try:
                        await asyncio.wait_for(asyncio.sleep(60), timeout=no_data_timeout)
                    except asyncio.TimeoutError:
                        return
                endpos = min(len(video), pos+size)
                part = Part('video/mp2t', video[pos:endpos],
                            audio if pos == 0 else None, 1)
                yield part
                pos = endpos
            yield Part('application/json', json.dumps(
                {'params': {'event_type': 'stream_status', 'status': 'finished'}}).encode())
        finally:
            camera.active -= 1


class FakeCamera(Camera):
    def __init__(self, delay=0.0, mode='day'):
        super().__init__('fake', 'hunter2')
        self.delay, self.down, self.stale, self.badauth, self.busy, self.hang = delay, False, False, False, 0, 0
        self.mode = mode
        self.employed = 0
        self.active = self.fetched = self.tries = 0
        self.chunk_size = 65536
        self.chunk_delay = 0.0
        self.stall_once = False
        self.strip_pts = True
        self.cache = {}
        self.overwrites = {}
        self.preview_active = 0
        self.preview_max = 2
        self.preview_count = 0
        self.preview_starts = []
        self.preview_end = False
        self.preview_error = 0
        self.preview_drop = 0
        self.preview_stall = 0
        self.preview_hang = 0
        self.preview_speed = 1.0
        # Small, real-time paced parts (about 16 fps at speed 1) so live
        # latency measurements reflect camera-to-player delay.
        self.preview_step = 4096

    def _login(self):
        self.tries += 1
        if self.badauth:
            raise Exception('Invalid authentication data hunter2')
        if self.down:
            raise ConnectionRefusedError('down')
        return Client(self)

    def _chunk(self, start, end):
        key = (self.mode, start, end)
        if key in self.cache:
            return self.cache[key]
        from media import _make_ts
        master = _master(self.mode)
        if self.mode == 'night':
            gop_ticks, phase_ticks = 252000, 90000
        else:
            gop_ticks, phase_ticks = 180000, 45000
        s_ticks, e_ticks = start*90000, end*90000
        k0 = (s_ticks-phase_ticks)//gop_ticks
        k1 = -((-(e_ticks-phase_ticks))//gop_ticks)
        n_gops = max(1, k1-k0)
        n_frames = n_gops*_GOP_FRAMES
        frames = master['frames']
        total_gops = master['gops']
        selected = []
        for g in range(k0, k1):
            base = (g % total_gops)*_GOP_FRAMES
            selected.extend(frames[base:base+_GOP_FRAMES])
        # Rebase the master payloads into a clean chunk with wall-relative PTS.
        frame_ticks = master['frame_ticks']
        selected = [dict(frame, clean=frame['clean']) for frame in selected]
        video = _make_ts(selected, [i*frame_ticks for i in range(n_frames)])
        if self.strip_pts:
            video = _strip_pts(video)
        rate = 8000
        audio_master = master['audio']
        if audio_master:
            total_ticks = total_gops*_GOP_FRAMES*frame_ticks
            offset = round((k0*_GOP_FRAMES*frame_ticks)/90000*rate) % len(audio_master)
            length = round((n_frames*frame_ticks)/90000*rate)
            pieces = []
            pos = offset
            remaining = length
            while remaining > 0:
                take = min(remaining, len(audio_master)-pos)
                pieces.append(audio_master[pos:pos+take])
                remaining -= take
                pos = 0
            audio = b''.join(pieces) if length else b''
        else:
            audio = b''
        result = (video, audio, 'alaw')
        if len(self.cache) >= 20:  # keep the stub out of memory measurements
            self.cache.clear()
        self.cache[key] = result
        return result


def app():
    os.umask(0o077)
    camera = FakeCamera(float(os.environ.get('FAKE_DELAY', '1.2')))
    camera.preview_speed = float(os.environ.get('PREVIEW_SPEED', '1.0'))
    _preview_master()  # generate once at worker boot, not during the first stream
    application = viewer.create_app(camera, '/tmp', '/tmp/tapo-web', int(os.environ.get('CACHE_MB', '160'))*1024**2,
                                    os.environ.get('GATEWAY_IP', '127.0.0.1'), os.environ.get('PUBLIC_HOST', 't.local'), 'x')

    @application.get('/_test/offline')
    def _offline():
        camera.down, camera.retry_at = True, 0
        return 'ok'

    @application.get('/_test/online')
    def _online():
        camera.down, camera.retry_at = False, 0
        return 'ok'

    @application.get('/_test/marker')
    def _marker():
        at = float(request.args['at'])
        label = request.args.get('label', 'Doorbell')
        icon = request.args.get('icon', 'bell')
        application.index.add_marker(at, label, icon)
        return 'ok'

    @application.get('/_test/markers/clear')
    def _clear_markers():
        with application.index.lock, application.index.db:
            application.index.db.execute('DELETE FROM marker')
        return 'ok'

    @application.get('/_test/overwrite')
    def _overwrite():
        day = request.args['day']
        hour = int(request.args['hour'])
        camera.overwrites.pop(day, None)
        with application.index.lock, application.index.db:
            application.index.db.execute('DELETE FROM seen WHERE day=?', (day,))
        application.index.refresh(day)
        from camera import day_bounds
        cutoff = day_bounds(day.replace('-', ''))[0]+hour*3600
        camera.overwrites[day] = cutoff
        with application.index.lock, application.index.db:
            application.index.db.execute('DELETE FROM seen WHERE day=?', (day,))
        return 'ok'

    return application
