"""Private viewer for recordings on a Tapo camera's SD card."""
import atexit
import datetime as dt
import hmac
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo

from flask import Flask, Response, abort, jsonify, request, send_file

from cache import Cache
from camera import SITE_TIMEZONE, day_bounds
from live import Live
from markers import MarkerService
from media import Media, Piece, contains, plan, playlist
from service import EXPORT, Camera, CameraError

root = Path(__file__).resolve().parent
log = logging.getLogger('tapo.viewer')
ASSETS = ('style.css', 'player.js', 'timeline.js', 'viewer.js', 'hls.light.min.js', 'manifest.webmanifest', 'icon.svg')
WINDOW = 3600
KEEP_DAYS = 30
MAX_EXPORT = 600


class Index:
    """Recording and event lists, kept so history still loads without the camera."""

    def __init__(self, path, camera):
        self.camera = camera
        self.lock = threading.Lock()
        self.refreshing = threading.Lock()
        self.tried = {}
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.db:
            for table in ('rec', 'ev'):
                self.db.execute(f'CREATE TABLE IF NOT EXISTS {table}'
                                '(day TEXT, start INTEGER, stop INTEGER, kind TEXT, PRIMARY KEY(day, start))')
            self.db.execute('CREATE TABLE IF NOT EXISTS seen(day TEXT PRIMARY KEY, at REAL, correction INTEGER)')
            self.db.execute('CREATE TABLE IF NOT EXISTS marker'
                            '(day TEXT, at REAL, label TEXT, icon TEXT, PRIMARY KEY(day, at, label, icon))')

    def query(self, sql, *values):
        with self.lock:
            return self.db.execute(sql, values).fetchall()

    def add_marker(self, at, label, icon):
        day = dt.datetime.fromtimestamp(at, ZoneInfo(SITE_TIMEZONE)).date().isoformat()
        oldest = (dt.date.fromisoformat(today())-dt.timedelta(days=KEEP_DAYS)).isoformat()
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO marker VALUES(?,?,?,?)', (day, float(at), label, icon))
            self.db.execute('DELETE FROM marker WHERE day<?', (oldest,))
        return day

    def markers(self, day):
        return self.query('SELECT at, label, icon FROM marker WHERE day=? ORDER BY at', day)

    def refresh(self, day):
        """Read a day from the camera when stale. Returns the error, if any."""
        if day > today():
            return None
        limit = 30 if day == today() else 900
        with self.refreshing:
            seen = self.query('SELECT at FROM seen WHERE day=?', day)
            if seen and 0 <= time.time()-seen[0][0] < limit:
                return None
            try:
                recordings, events, correction = self.camera.day(day)
            except CameraError as exc:
                return exc
            with self.lock, self.db:
                # Recording spans always mirror what is still on the card.
                self.db.execute('DELETE FROM rec WHERE day=?', (day,))
                self.db.executemany('INSERT OR REPLACE INTO rec VALUES(?,?,?,?)',
                                    [(day, *row) for row in recordings])
                # The camera is authoritative from its earliest remaining
                # recording onwards. Older events are kept so the event list
                # outlives clips the SD card has overwritten. If there are no
                # recordings at all, keep the stored events too.
                if recordings:
                    earliest = min(row[0] for row in recordings)
                    self.db.execute('DELETE FROM ev WHERE day=? AND start>=?', (day, earliest))
                self.db.executemany('INSERT OR REPLACE INTO ev VALUES(?,?,?,?)',
                                    [(day, *row) for row in events])
                self.db.execute('INSERT OR REPLACE INTO seen VALUES(?,?,?)', (day, time.time(), correction))
                oldest = (dt.date.fromisoformat(today())-dt.timedelta(days=KEEP_DAYS)).isoformat()
                for table in ('rec', 'ev', 'seen', 'marker'):
                    self.db.execute(f'DELETE FROM {table} WHERE day<?', (oldest,))
        return None

    def pieces(self, start, end):
        rows = self.query('SELECT start, stop FROM rec WHERE stop>? AND start<?', start-WINDOW*2, end)
        return plan(rows, start, end, int(time.time()))


def today():
    return dt.datetime.now(ZoneInfo(SITE_TIMEZONE)).date().isoformat()


def rss():
    try:
        return int(Path('/proc/self/statm').read_text().split()[1])*os.sysconf('SC_PAGE_SIZE')
    except OSError:
        return None


def create_app(camera, state, cache_root, cache_bytes, gateway, host, origin, live=None,
               origin_header=None, mqtt_credential=None):
    if origin_header is None:
        origin_header = os.environ.get('ORIGIN_HEADER') or 'X-MW-Origin'
    if mqtt_credential is None:
        credentials = os.environ.get('CREDENTIALS_DIRECTORY')
        if credentials:
            mqtt_credential = Path(credentials)/'mqtt'
    app = Flask(__name__, static_folder=None)
    cache = Cache(cache_root, cache_bytes)
    media = Media(camera, cache)
    index = Index(Path(state)/'index.sqlite', camera)
    markers = MarkerService(index, mqtt_credential)
    markers.start()
    exporting = threading.Semaphore(1)
    dates = {'at': 0.0, 'days': []}
    if live is None:
        live_root = Path(cache_root).parent / 'tapo-live'
        live = Live(camera, live_root)
    app.live = live
    app.index = index
    app.markers = markers

    @app.before_request
    def guard():
        if request.remote_addr != gateway:
            abort(403)
        if request.path == '/health':
            return 'ok'
        if request.host != host or not hmac.compare_digest(
                request.headers.get(origin_header, '').encode(), origin.encode()):
            abort(403)

    @app.after_request
    def private(response):
        response.headers.setdefault('Cache-Control', 'private, no-store')
        response.headers.update({
            'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' blob:; media-src 'self' blob:; worker-src 'self' blob:; "
                                       "frame-ancestors 'none'; base-uri 'none'"})
        return response

    @app.errorhandler(CameraError)
    def camera_error(exc):
        status = {'missing': 404, 'superseded': 409}.get(exc.code, 503)
        response = jsonify(error=exc.code, retry=exc.retry)
        response.headers['Retry-After'] = str(exc.retry)
        return response, status

    @app.get('/')
    def home():
        return send_file(root/'index.html')

    @app.get('/<name>')
    def asset(name):
        if name not in ASSETS:
            abort(404)
        return send_file(root/name)

    @app.get('/status')
    def status():
        return dict(camera=camera.status(), cache=cache.stats(), live=live.status(),
                    mqtt=markers.status(), rss=rss(), threads=threading.active_count())

    @app.get('/days')
    def days():
        error = None
        if time.time()-dates['at'] > 900:
            until = dt.date.fromisoformat(today())
            try:
                dates['days'] = camera.days((until-dt.timedelta(days=60)).strftime('%Y%m%d'), until.strftime('%Y%m%d'))
                dates['at'] = time.time()
            except CameraError as exc:
                error = exc.code
        return dict(days=dates['days'], error=error)

    def marker_events(day):
        return [dict(start=at, end=at, kind='marker', marker=True, label=label, icon=icon)
                for at, label, icon in index.markers(day)]

    def valid_day(day):
        try:
            if dt.date.fromisoformat(day).isoformat() != day:
                abort(400)
        except ValueError:
            abort(400)

    @app.get('/day/<day>')
    def day_data(day):
        valid_day(day)
        error = index.refresh(day)
        start, end = day_bounds(day.replace('-', ''))
        seen = index.query('SELECT at, correction FROM seen WHERE day=?', day)
        spans = []
        for piece in index.pieces(start, end):
            stop = piece.start+piece.length
            if spans and spans[-1][1] == piece.start:
                spans[-1][1] = stop
            else:
                spans.append([piece.start, stop])
        recordings = index.query('SELECT start, stop FROM rec WHERE day=?', day)
        latest = max((stop for _, stop in recordings), default=None)
        events = index.query('SELECT start, stop, kind FROM ev WHERE day=? ORDER BY start', day)
        items = []
        for a, b, k in events:
            item = dict(start=a, end=b, kind=k)
            overlap = any(rec_start < b and a < rec_stop for rec_start, rec_stop in recordings)
            # An event in the growing tail may not have its newest recording
            # listed yet, so only mark events with no footage left unavailable.
            pending_tail = (latest is not None and b > latest) or (latest is None and day == today())
            if not overlap and not pending_tail:
                item['unavailable'] = True
            items.append(item)
        items.extend(marker_events(day))
        items.sort(key=lambda item: item['start'])
        return dict(start=start, end=end, spans=spans, error=error.code if error else None,
                    retry=error.retry if error else None, updated=seen[0][0] if seen else None,
                    correction=seen[0][1] if seen else 0, events=items)

    @app.get('/markers/<day>')
    def day_markers(day):
        valid_day(day)
        return dict(markers=marker_events(day))

    @app.get('/vod/<int:start>.m3u8')
    def vod(start):
        pieces = index.pieces(start, start+WINDOW)
        if not pieces:
            abort(404)
        media.seek()
        return Response(playlist(pieces, start), mimetype='application/vnd.apple.mpegurl')

    @app.get('/segment/<name>')
    def segment(name):
        match = re.fullmatch(r'(\d{9,10})-(\d{1,2})\.ts', name)
        if not match:
            abort(404)
        start, length = map(int, match.groups())
        if not contains(index.pieces(start, start+1), start, length):
            abort(410)
        return send_file(media.segment(Piece(start, length)), mimetype='video/mp2t')

    @app.get('/thumb/<int:start>')
    def thumb(start):
        if not index.query('SELECT 1 FROM ev WHERE start=?', start):
            abort(404)
        return send_file(media.thumbnail(start), mimetype='image/jpeg')

    @app.get('/download/<int:start>/<int:end>')
    def download(start, end):
        if not 0 < end-start <= MAX_EXPORT:
            abort(400)
        pieces = index.pieces(start, end)
        if not pieces:
            abort(404)
        if not exporting.acquire(blocking=False):
            raise CameraError('busy', 'another download is running', 10)
        try:
            stream = media.export(pieces, EXPORT)
        except BaseException:
            exporting.release()
            raise
        response = Response(stream, mimetype='video/mp4')
        # Runs when the response closes, including when the browser goes away.
        response.call_on_close(exporting.release)
        name = dt.datetime.fromtimestamp(start, ZoneInfo(SITE_TIMEZONE)).strftime('%Y-%m-%d_%H-%M-%S')
        response.headers['Content-Disposition'] = f'attachment; filename="{name}.mp4"'
        return response

    live_errors = {
        'offline': 'the camera preview is offline',
        'auth': 'camera login failed',
        'busy': 'the camera is busy',
        'api': 'the camera refused the preview',
        'slow': 'the preview did not start in time',
    }

    def live_error(error):
        code = error if error in ('offline', 'auth', 'busy', 'api') else 'slow'
        retry = 2
        camera_status = camera.status()
        if code in ('offline', 'auth', 'busy'):
            retry = camera_status.get('retry') or retry
        raise CameraError(code, live_errors.get(error, 'live preview unavailable'), retry)

    @app.get('/live/<quality>/index.m3u8')
    def live_playlist(quality):
        if quality not in ('sd', 'hd'):
            abort(404)
        stream = live.touch(quality)
        error = stream.wait_for_media(live.FIRST_SEGMENT_TIMEOUT)
        if error:
            if error == 'idle':
                abort(503)
            live_error(error)
        return Response(stream.playlist(), mimetype='application/vnd.apple.mpegurl')

    @app.get('/live/sd/stream.mp4')
    def live_stream():
        from live import CLOSED
        stream = live.touch('sd')
        subscriber, error = stream.subscribe(live.FIRST_SEGMENT_TIMEOUT)
        if error == 'full':
            response = jsonify(error='busy', retry=2)
            response.headers['Retry-After'] = '2'
            return response, 503
        if error:
            if error == 'idle':
                abort(503)
            live_error(error)

        def generate():
            try:
                initial = subscriber.initial
                subscriber.initial = []
                yield subscriber.init
                for fragment in initial:
                    stream.keepalive()
                    yield fragment
                while True:
                    stream.keepalive()
                    chunk = subscriber.get(1.0)
                    if chunk is CLOSED:
                        break
                    if chunk is not None:
                        yield chunk
            finally:
                stream.release(subscriber)

        # The Content-Type is assembled from the init segment's avcC so the
        # browser checks MediaSource support against the actual codec string.
        response = Response(generate())
        response.headers['Content-Type'] = (
            f'video/mp4; codecs="{subscriber.codecs}"')
        response.headers['Cache-Control'] = 'no-store'
        response.call_on_close(lambda: stream.release(subscriber))
        return response

    @app.get('/live/<quality>/<name>')
    def live_segment(quality, name):
        if quality not in ('sd', 'hd'):
            abort(404)
        if not re.fullmatch(r'seg\d+\.ts', name):
            abort(404)
        stream = live.touch(quality)
        path = stream.dir / name
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype='video/mp2t')

    return app


def from_env():
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    logging.getLogger('pytapo').setLevel(logging.ERROR)
    os.umask(0o077)
    credentials = Path(os.environ['CREDENTIALS_DIRECTORY'])
    origin = (credentials/'origin').read_text().strip()
    if not origin:
        raise RuntimeError('Missing gateway credential')
    camera = Camera(os.environ['TAPO_HOST'], (credentials/'camera').read_text().rstrip('\n'))
    atexit.register(camera.close)
    application = create_app(camera, os.environ['STATE_DIRECTORY'], os.environ['CACHE_DIRECTORY'],
                             int(os.environ.get('CACHE_MB', '160'))*1024**2,
                             os.environ['GATEWAY_IP'], os.environ['PUBLIC_HOST'], origin,
                             origin_header=os.environ.get('ORIGIN_HEADER') or 'X-MW-Origin',
                             mqtt_credential=credentials/'mqtt')
    atexit.register(application.live.close)
    atexit.register(application.markers.close)
    return application
