"""One long-lived, logged-in connection to the camera, shared by every request."""
import asyncio
from collections import deque
from contextlib import contextmanager
import concurrent.futures
import itertools
import json
import logging
import socket
import threading
import time

from camera import day_bounds, decode_event, flatten_days, flatten_recordings

log = logging.getLogger('tapo.camera')

PLAY, EXPORT, THUMB = 0, 1, 2
BUSY_CODES = (-52405, -52407, -52417, -52435)
USER_BUSY_CODES = (-71102, -71101)
MAX_MEDIA_BYTES = 32*1024**2
# Keep these consistent with gunicorn's 120 s worker timeout:
# slot wait (40 s) + download cap (75 s) < 120 s; single-flight (85 s) < 120 s.
SLOT_WAIT = 40.0
SINGLEFLIGHT_WAIT = 85.0
MEDIA_TIMEOUT = 75.0
STALL_TIMEOUT = 7.0
SLOW_KBPS = 100.0


class CameraError(Exception):
    """code: busy, slow, offline, auth, api, superseded or missing."""

    def __init__(self, code, message='', retry=2):
        super().__init__(message or code)
        self.code = code
        self.retry = max(1, round(retry))


class MediaStall(Exception):
    """The media stream stopped making progress before finishing."""


class MediaSlot:
    """The camera serves one download at a time. Best priority first, then newest,
    so the position being watched beats abandoned seeks. Queues are bounded."""

    def __init__(self, limits):
        self.limits = limits
        self.cond = threading.Condition()
        self.waiting = []
        self.busy = False
        self.order = itertools.count()

    @contextmanager
    def hold(self, priority, timeout=SLOT_WAIT):
        ticket = (priority, -next(self.order))
        deadline = time.monotonic()+timeout
        with self.cond:
            self.waiting.append(ticket)
            same = [t for t in self.waiting if t[0] == priority]
            if len(same) > self.limits[priority]:
                self.waiting.remove(max(same))  # the oldest
                self.cond.notify_all()
            try:
                while self.busy or min(self.waiting, default=None) != ticket:
                    left = deadline-time.monotonic()
                    if ticket not in self.waiting:
                        raise CameraError('superseded', 'newer request took this place')
                    if left <= 0:
                        raise CameraError('busy', 'timed out waiting for the camera')
                    self.cond.wait(left)
                self.busy = True
            finally:
                if ticket in self.waiting:
                    self.waiting.remove(ticket)
                self.cond.notify_all()
        try:
            yield
        finally:
            with self.cond:
                self.busy = False
                self.cond.notify_all()

    def drop_waiting(self, priority):
        """Drop queued requests of one priority (used when a new seek supersedes them)."""
        with self.cond:
            self.waiting = [t for t in self.waiting if t[0] != priority]
            self.cond.notify_all()


def classify(exc):
    text = str(exc)
    if any(s in text for s in ('Invalid authentication data', 'DEVICE_BLOCKED', 'Temporary Suspension',
                               'padding is incorrect', 'AUTHENTICATION_FAILED')) \
            or getattr(exc, 'status_code', None) == 401:
        return 'auth'
    if any(str(code) in text for code in USER_BUSY_CODES) \
            or 'USER_ID_EMPLOYED' in text or 'USER_ID_FULL' in text:
        return 'busy'
    if text.startswith('Error: '):
        return 'api'  # the camera answered; the connection is fine
    return 'offline'


class _Download:
    """Cancellation and progress bookkeeping for one in-flight media download."""

    def __init__(self, start, end, priority):
        self.start, self.end, self.priority = start, end, priority
        self.cancelled = threading.Event()
        self.done = threading.Event()
        self.task = None
        self.loop = None
        self.bytes = 0
        self.attempt_bytes = 0
        self.started = time.monotonic()

    def cancel(self):
        if self.done.is_set():
            return
        self.cancelled.set()
        task, loop = self.task, self.loop
        if task is not None and loop is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass


class Camera:
    ATTEMPTS = 3
    MEDIA_TIMEOUT = MEDIA_TIMEOUT
    STALL_TIMEOUT = STALL_TIMEOUT

    def __init__(self, host, password, user='admin'):
        self.host, self.user, self._password = host, user, password
        self.control = threading.Lock()
        self.slot = MediaSlot({PLAY: 4, EXPORT: 1, THUMB: 3})
        self.client = None
        self.state = 'idle'
        self.failures = 0
        self.user_failures = 0
        self.retry_at = 0.0
        self.last_call = 0.0
        self.logins = 0
        self._active_lock = threading.Lock()
        self._active = None
        self._speed_lock = threading.Lock()
        self._speed_samples = deque()
        self._speed_window = 5.0
        self._slow_mark = False
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, name='camera-media', daemon=True)
        self._loop_thread.start()

    # -- connection -----------------------------------------------------------

    def _login(self):
        from pytapo import Tapo
        socket.create_connection((self.host, 443), timeout=4).close()
        client = Tapo(self.host, self.user, self._password, self._password,
                      printDebugInformation=False, printWarnInformation=False,
                      redactConfidentialInformation=True)
        client.getTimeCorrection()
        return client

    def _connected(self):
        """Current client. Call with the control lock held."""
        if self.client is None:
            wait = self.retry_at-time.monotonic()
            if wait > 0 and self.state in ('auth', 'offline'):
                raise CameraError(self.state, 'waiting before the next login', wait)
            try:
                self.client = self._login()
            except CameraError:
                raise
            except Exception as exc:
                raise self._failed(exc) from None
            self.logins += 1
            log.info('camera login ok')
        return self.client

    def connect(self):
        """Return the shared logged-in client, released before streaming.

        Live preview reuses the single camera login and the auth back-off, but
        holds no control lock and takes no MediaSlot while it streams.
        """
        with self.control:
            return self._connected()

    def _clear_failures(self):
        self.failures = 0
        self.user_failures = 0
        self.retry_at = 0.0

    def _ok(self):
        self._clear_failures()
        self.state = 'ok'

    def _busy(self, exc, user=False):
        """Camera/user-pool busy: keep the logged-in client, back off briefly."""
        detail = f'{type(exc).__name__}: {exc}'.replace(self._password, '[redacted]')[:300]
        self.user_failures += 1
        delay = min(60, 15*2**(min(self.user_failures, 3)-1))
        self.state = 'busy'
        self.retry_at = time.monotonic()+delay
        log.warning('camera busy%s, next attempt in %ss: %s',
                    ' (user id pool)' if user else '', delay, detail)
        return CameraError('busy', detail, delay)

    def _require_user(self, client):
        """Get the camera playback user id, respecting its back-off and keeping the session."""
        if self.state == 'busy':
            wait = self.retry_at-time.monotonic()
            if wait > 0:
                raise CameraError('busy', 'waiting before retrying the camera user id', wait)
        try:
            return client.getUserID()
        except Exception as exc:
            if classify(exc) == 'busy':
                raise self._busy(exc, user=True) from None
            raise

    def _failed(self, exc):
        """Record a failure and return the error to raise."""
        code = classify(exc)
        detail = f'{type(exc).__name__}: {exc}'.replace(self._password, '[redacted]')[:300]
        if code == 'api':
            log.warning('camera refused a request: %s', detail)
            return CameraError('api', detail)
        if code == 'busy':
            return self._busy(exc, user=True)
        self.failures += 1
        # Login failures count towards the camera's lockout, so back right off.
        delay = min(3600, 300*2**(self.failures-1)) if code == 'auth' else min(60, 2**self.failures)
        self.state, self.retry_at, old = code, time.monotonic()+delay, self.client
        self.client = None
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        log.warning('camera %s, next attempt in %ss: %s', code, delay, detail)
        return CameraError(code, detail, delay)

    def _call(self, function, user=False):
        """Run one control request, logging in again once if a session went stale."""
        with self.control:
            for attempt in range(2):
                reused = self.client is not None
                client = self._connected()
                # Repeating a request within a second is refused by the firmware.
                time.sleep(max(0, self.last_call+1-time.monotonic()))
                try:
                    if user:
                        self._require_user(client)
                    result = function(client)
                    if user or not (self.state == 'busy' and self.retry_at > time.monotonic()):
                        self._ok()
                    return result
                except CameraError:
                    raise
                except Exception as exc:
                    code = classify(exc)
                    if code == 'busy':
                        raise self._busy(exc, user=True) from None
                    if code == 'offline' and reused and attempt == 0:
                        log.info('camera session went stale (%s), logging in again', type(exc).__name__)
                        self.client = None
                        try:
                            client.close()
                        except Exception:
                            pass
                        continue
                    raise self._failed(exc) from None
                finally:
                    self.last_call = time.monotonic()

    # -- index ----------------------------------------------------------------

    def day(self, day):
        """(recordings, events, clock correction); times are camera epoch seconds."""
        compact = day.replace('-', '')
        start, end = day_bounds(compact)

        def read(client):
            correction = int(client.getTimeCorrection() or 0)
            recordings = flatten_recordings(client.getRecordings(compact))
            events = []
            for row in client.getEvents(start-correction, end-correction) or []:
                row = dict(row, start_time=int(row['start_time'])-correction,
                           end_time=int(row['end_time'])-correction)
                events.append(decode_event(row, correction))
            return ([(r['start'], r['end'], r['type']) for r in recordings],
                    [(e['start'], e['end'], e['event']) for e in events if e['event'] != 'continuous'],
                    correction)
        return self._call(read, user=True)

    def days(self, since, until):
        return self._call(lambda c: flatten_days(c.getRecordingsList(since, until)))

    # -- media ----------------------------------------------------------------

    def clip(self, start, end, priority=PLAY):
        """(MPEG-TS video, raw G.711 audio, codec) as sent for [start, end)."""
        video, audio, codec, _ = self._media(start, end, 0, priority)
        if not video:
            raise CameraError('missing', 'the camera returned no video')
        return video, audio, codec

    def thumbnail(self, start):
        image = self._media(start, None, 2, THUMB)[3]
        if not image:
            raise CameraError('missing', 'the camera has no thumbnail')
        return image

    def _note_bytes(self, count):
        if count <= 0:
            return
        now = time.monotonic()
        with self._speed_lock:
            self._speed_samples.append((now, count))
            cutoff = now-self._speed_window
            while self._speed_samples and self._speed_samples[0][0] < cutoff:
                self._speed_samples.popleft()

    def recent_kbps(self):
        now = time.monotonic()
        with self._speed_lock:
            cutoff = now-self._speed_window
            while self._speed_samples and self._speed_samples[0][0] < cutoff:
                self._speed_samples.popleft()
            samples = list(self._speed_samples)
        if not samples:
            return 0.0
        total = sum(size for _, size in samples)
        elapsed = max(0.25, min(self._speed_window, now-samples[0][0]))
        return total/(elapsed*1024)

    def cancel_playback(self):
        """Cancel the active playback download and drop stale queued playback seeks."""
        self.slot.drop_waiting(PLAY)
        with self._active_lock:
            token = self._active
        if token is not None and token.priority == PLAY:
            token.cancel()

    def _media(self, start, end, media_type, priority):
        if priority == PLAY:
            with self._active_lock:
                active = self._active
            # A forward look-ahead near the active clip is sequential playback;
            # a jump elsewhere is a new seek and must not wait behind it.
            if active is not None and active.priority == PLAY and not active.done.is_set():
                if start < active.start or start > active.end+60:
                    active.cancel()
        with self.slot.hold(priority, timeout=SLOT_WAIT):
            with self.control:
                try:
                    client = self._connected()
                    self._require_user(client)
                except CameraError:
                    raise
                except Exception as exc:
                    if classify(exc) == 'busy':
                        raise self._busy(exc, user=True) from None
                    raise self._failed(exc) from None
            token = _Download(start, end, priority)
            with self._active_lock:
                self._active = token
            self._slow_mark = False
            started = time.monotonic()
            # The overall cap includes retries (but small patched timeouts in
            # tests still get enough room for the scripted stall/busy retries).
            overall_deadline = started+max(self.MEDIA_TIMEOUT, 10.0)
            try:
                attempt = 1
                while attempt <= self.ATTEMPTS:
                    if token.cancelled.is_set():
                        raise CameraError('superseded', 'download was superseded', 1)
                    remaining = min(self.MEDIA_TIMEOUT, overall_deadline-time.monotonic())
                    if remaining <= 0:
                        self.state = 'slow'
                        raise CameraError('slow', 'the camera download took too long', 2)
                    token.attempt_bytes = 0
                    token.loop = self.loop
                    future = asyncio.run_coroutine_threadsafe(
                        self._run_fetch(token, client, start, end, media_type, remaining), self.loop)
                    try:
                        result = future.result(remaining+5)
                        self._clear_failures()
                        elapsed = time.monotonic()-started
                        avg_kbps = token.bytes/(max(elapsed, 0.25)*1024)
                        self.state = 'slow' if (self._slow_mark or elapsed >= 1.0 and avg_kbps < SLOW_KBPS) else 'ok'
                        return result
                    except concurrent.futures.CancelledError:
                        if token.cancelled.is_set():
                            raise CameraError('superseded', 'download was superseded', 1) from None
                        self.state = 'slow'
                        raise CameraError('slow', 'the camera download was cancelled', 2) from None
                    except concurrent.futures.TimeoutError:
                        future.cancel()
                        if token.cancelled.is_set():
                            raise CameraError('superseded', 'download was superseded', 1) from None
                        self._slow_mark = True
                        self.state = 'slow'
                        if token.attempt_bytes == 0 and attempt < self.ATTEMPTS:
                            log.info('media stalled, attempt %s', attempt)
                            time.sleep(attempt)
                            attempt += 1
                            continue
                        raise CameraError('slow', 'the camera download took too long', 2) from None
                    except MediaStall:
                        if token.cancelled.is_set():
                            raise CameraError('superseded', 'download was superseded', 1) from None
                        self._slow_mark = True
                        self.state = 'slow'
                        if attempt >= self.ATTEMPTS:
                            raise CameraError('slow', 'the camera link is too slow', 2) from None
                        log.info('media stalled, attempt %s', attempt)
                        time.sleep(attempt)
                        attempt += 1
                        continue
                    except CameraError as exc:
                        if token.cancelled.is_set() or exc.code == 'superseded':
                            raise CameraError('superseded', 'download was superseded', 1) from None
                        if exc.code == 'busy':
                            self.state = 'busy'
                            if attempt >= self.ATTEMPTS:
                                raise
                            log.info('camera busy, attempt %s', attempt)
                            time.sleep(attempt)
                            attempt += 1
                            continue
                        if exc.code == 'slow':
                            self._slow_mark = True
                            self.state = 'slow'
                            raise
                        if exc.code == 'api':
                            raise
                        raise
                    except Exception as exc:
                        if token.cancelled.is_set():
                            raise CameraError('superseded', 'download was superseded', 1) from None
                        code = classify(exc)
                        if code == 'auth':
                            with self.control:
                                raise self._failed(exc) from None
                        if code == 'busy':
                            with self.control:
                                raise self._busy(exc, user=True) from None
                        if isinstance(exc, (ConnectionError, OSError)) or code == 'offline':
                            if attempt < self.ATTEMPTS:
                                self._slow_mark = True
                                log.info('media attempt %s dropped: %s', attempt, type(exc).__name__)
                                time.sleep(attempt)
                                attempt += 1
                                continue
                            with self.control:
                                raise self._failed(exc) from None
                        if code == 'api':
                            raise CameraError('api', str(exc)[:300]) from None
                        self._slow_mark = True
                        self.state = 'slow'
                        if attempt >= self.ATTEMPTS:
                            raise CameraError('slow', str(exc)[:300] or 'camera media failed', 2) from None
                        log.info('media attempt %s failed: %s', attempt, type(exc).__name__)
                        time.sleep(attempt)
                        attempt += 1
                raise CameraError('slow', 'the camera link is too slow', 2)
            finally:
                token.done.set()
                with self._active_lock:
                    if self._active is token:
                        self._active = None

    async def _run_fetch(self, token, client, start, end, media_type, limit):
        token.loop = asyncio.get_running_loop()
        token.task = asyncio.current_task()
        try:
            if token.cancelled.is_set():
                raise CameraError('superseded', 'download was superseded', 1)
            try:
                return await asyncio.wait_for(self._fetch(client, start, end, media_type), timeout=limit)
            except asyncio.TimeoutError:
                if token.attempt_bytes:
                    raise CameraError('slow', 'the camera download took too long', 2) from None
                raise MediaStall('download timed out with no data') from None
        finally:
            if token.task is asyncio.current_task():
                token.task = None

    async def _fetch(self, client, start, end, media_type):
        from pytapo.media_stream._utils import StreamType
        token = self._active
        session = await asyncio.to_thread(client.getMediaSession, StreamType.Download)
        session.set_window_size(200)
        params = {'client_id': client.getUserID(), 'channels': [0], 'media_type': media_type,
                  'start_time': str(start), 'player_id': client.playerID}
        if end is not None:
            params['end_time'] = str(end)
        request = json.dumps({'type': 'request', 'seq': 1, 'params': {'download': params, 'method': 'get'}})
        video, audio, codec, image = bytearray(), bytearray(), 'alaw', None
        async with session:
            stream = session.transceive(request, no_data_timeout=self.STALL_TIMEOUT)
            try:
                async for part in stream:
                    if token is not None and token.cancelled.is_set():
                        raise CameraError('superseded', 'download was superseded', 1)
                    if part.mimetype == 'video/mp2t':
                        chunk = part.plaintext
                        video += chunk
                        if token is not None:
                            token.bytes += len(chunk)
                            token.attempt_bytes += len(chunk)
                            self._note_bytes(len(chunk))
                            if time.monotonic()-token.started >= 1.0 and self.recent_kbps() < SLOW_KBPS:
                                self.state = 'slow'
                        if part.audioPayload:
                            audio += part.audioPayload
                            if token is not None:
                                token.bytes += len(part.audioPayload)
                                token.attempt_bytes += len(part.audioPayload)
                            codec = 'mulaw' if int(part.audioPayloadType) == 0 else 'alaw'
                        if len(video) > MAX_MEDIA_BYTES:
                            raise CameraError('api', 'clip is larger than expected')
                    elif part.mimetype == 'image/jpeg':
                        image = bytes(part.plaintext)
                    elif part.mimetype == 'application/json':
                        body = json.loads(part.plaintext).get('params') or {}
                        error = body.get('error_code')
                        if error in BUSY_CODES:
                            raise CameraError('busy', f'camera busy ({error})')
                        if error:
                            raise CameraError('api', f'camera refused media ({error})')
                        if body.get('event_type') == 'stream_status' and body.get('status') == 'finished':
                            return video, audio, codec, image
            finally:
                try:
                    await stream.aclose()
                except Exception:
                    pass
        if media_type == 2:
            return video, audio, codec, image  # silence means no thumbnail exists
        raise MediaStall('camera stopped sending before the clip finished')

    def close(self):
        """Close the camera client cleanly on shutdown."""
        self.cancel_playback()
        with self.control:
            client, self.client = self.client, None
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        self._loop_thread.join(timeout=1)

    def status(self):
        return dict(state=self.state, retry=max(0, round(self.retry_at-time.monotonic())),
                    logins=self.logins, kbps=round(self.recent_kbps(), 1))
