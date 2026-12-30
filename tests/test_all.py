import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from cache import Cache
from camera import day_bounds, free_port
from fake import FakeCamera
import media as media_mod
from media import Media, Piece, plan, playlist
from live import (CLOSED, Live, Mp4Stream, codec_string,
                  fragment_has_video_keyframe, iter_boxes, parse_init)
import markers
from markers import ConfigError, MarkerService, parse_config, topic_matches
from service import EXPORT, PLAY, THUMB, CameraError, MediaSlot, classify
import viewer

H = {'Host': 't.local', 'X-MW-Origin': 'x'}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)/'c'
        self.addCleanup(self.dir.cleanup)

    def add(self, cache, name, size):
        with cache.work() as tmp:
            Path(tmp, 'f').write_bytes(b'x'*size)
            cache.put(tmp+'/f', name).close()

    def test_never_exceeds_limit_and_evicts_least_recent(self):
        cache = Cache(self.root, 1000, sweep_every=0)
        for i in range(50):
            self.add(cache, f'{i}', 300)
            os.utime(self.root/f'{i}', (time.time()-100+i,)*2)
            self.assertLessEqual(cache.stats()['bytes'], 1000)
        cache.open('47').close()
        self.add(cache, 'new', 300)
        self.assertEqual({p.name for p in self.root.iterdir()}, {'47', '49', 'new'})

    def test_restart_age_and_orphans(self):
        cache = Cache(self.root, 1000, max_age=60, sweep_every=0)
        self.add(cache, 'old', 10)
        os.utime(self.root/'old', (1, 1))
        (self.root/'work-dead').mkdir()
        os.utime(self.root/'work-dead', (1, 1))
        cache.sweep()
        self.assertEqual(list(self.root.iterdir()), [])
        self.add(cache, 'a', 10)
        Cache(self.root, 1000, sweep_every=0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_open_file_survives_eviction_and_oversize_refused(self):
        cache = Cache(self.root, 100, sweep_every=0)
        self.add(cache, 'a', 80)
        handle = cache.open('a')
        self.add(cache, 'b', 80)
        self.assertEqual(len(handle.read()), 80)
        handle.close()
        with self.assertRaises(ValueError):
            self.add(cache, 'c', 101)


class PlanTests(unittest.TestCase):
    def test_overlaps_gaps_and_grid(self):
        pieces = plan([(1000, 1035), (1020, 1052), (1100, 1125)], 0, 9999, 99999)
        covered = [t for p in pieces for t in range(p.start, p.start+p.length)]
        self.assertEqual(covered, [*range(1000, 1052), *range(1100, 1125)])
        self.assertTrue(all(2 <= p.length < 12 for p in pieces))
        self.assertEqual(playlist(pieces, 1003).count('DISCONTINUITY'), 1)

    def test_growing_recording_has_stable_tail(self):
        a = plan([(1000, 1100)], 0, 9999, 1163)
        b = plan([(1000, 1100)], 0, 9999, 1168)
        self.assertEqual(a, b)
        self.assertEqual(a[-1], Piece(1090, 10))


class SlotTests(unittest.TestCase):
    def test_newest_play_first_and_bounded(self):
        slot, order, errors = MediaSlot({PLAY: 2, EXPORT: 1, THUMB: 3}), [], []

        def want(name, priority):
            try:
                with slot.hold(priority):
                    order.append(name)
            except CameraError as exc:
                errors.append((name, exc.code))
        with slot.hold(PLAY):
            threads = []
            for name, priority in (('t', THUMB), ('p1', PLAY), ('p2', PLAY), ('p3', PLAY)):
                threads.append(threading.Thread(target=want, args=(name, priority)))
                threads[-1].start()
                time.sleep(.05)
        for t in threads:
            t.join()
        self.assertEqual((order, errors), (['p3', 'p2', 't'], [('p1', 'superseded')]))
        with slot.hold(PLAY):
            with self.assertRaises(CameraError), slot.hold(PLAY, timeout=.05):
                pass
        self.assertEqual(slot.waiting, [])


class CameraTests(unittest.TestCase):
    def test_one_login_shared_and_stale_session_recovers(self):
        camera = FakeCamera()
        camera.day('2026-12-28')
        camera.thumbnail(5)
        camera.stale = True
        self.assertTrue(camera.day('2026-12-28')[0])
        self.assertEqual(camera.logins, 2)

    def test_bad_password_backs_off_and_is_redacted(self):
        camera = FakeCamera()
        camera.badauth = True
        with self.assertLogs('tapo.camera') as logs:
            for _ in range(20):
                with self.assertRaises(CameraError) as caught:
                    camera.thumbnail(5)
                self.assertEqual(caught.exception.code, 'auth')
        self.assertEqual(camera.tries, 1)
        self.assertGreater(camera.status()['retry'], 290)
        self.assertNotIn('hunter2', ''.join(logs.output))

    def test_busy_and_stall_are_retried(self):
        camera = FakeCamera()
        camera.busy, camera.hang, camera.MEDIA_TIMEOUT = 1, 1, .3
        self.assertTrue(camera.thumbnail(5))
        self.assertEqual(camera.logins, 1)

    def test_offline_recovers(self):
        camera = FakeCamera()
        camera.down = True
        with self.assertRaises(CameraError):
            camera.day('2026-12-28')
        camera.down, camera.retry_at = False, 0
        self.assertTrue(camera.day('2026-12-28')[0])
        self.assertEqual(camera.status()['state'], 'ok')


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.camera = FakeCamera()
        cls.app = viewer.create_app(cls.camera, cls.dir.name, cls.dir.name+'/c', 160*1024**2, '127.0.0.1', 't.local', 'x')
        cls.day = cls.app.test_client().get('/day/2026-12-28', headers=H).json

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def get(self, path, **kw):
        response = self.app.test_client().get(path, headers=H, **kw)
        response.get_data()
        response.close()
        return response

    def probe(self, data, *entries):
        path = self.dir.name+'/probe'
        Path(path).write_bytes(data)
        return json.loads(subprocess.run(['ffprobe', '-v', 'error', '-of', 'json', *entries, path],
                                         check=True, capture_output=True).stdout)

    def test_guard(self):
        client = self.app.test_client()
        self.assertEqual(client.get('/').status_code, 403)
        self.assertEqual(client.get('/health').status_code, 200)
        self.assertEqual(client.get('/', headers={**H, 'X-MW-Origin': 'no'}).status_code, 403)
        self.assertEqual(client.get('/health', environ_base={'REMOTE_ADDR': '1.2.3.4'}).status_code, 403)

    def test_origin_header_name_is_configurable(self):
        with mock.patch.dict(os.environ, {'ORIGIN_HEADER': 'X-Proxy-Origin'}):
            app = viewer.create_app(self.camera, self.dir.name, self.dir.name+'/c', 1024**2,
                                    '127.0.0.1', 't.local', 'x')
        client = app.test_client()
        old = client.get('/', headers={'Host': 't.local', 'X-MW-Origin': 'x'})
        self.assertEqual(old.status_code, 403)
        old.close()
        new = client.get('/', headers={'Host': 't.local', 'X-Proxy-Origin': 'x'})
        self.assertEqual(new.status_code, 200)
        new.close()

    def test_day_has_continuous_spans(self):
        self.assertEqual(len(self.day['spans']), 2)
        self.assertGreater(sum(b-a for a, b in self.day['spans']), 80000)
        self.assertEqual(len(self.day['events']), 3)

    def test_joined_segments_are_seamless(self):
        start = self.day['start']+8*3600+4
        names = [l for l in self.get(f'/vod/{start}.m3u8').text.splitlines() if l.startswith('/segment')][:3]
        data = b''.join(self.get(n).data for n in names)
        packets = self.probe(data, '-show_packets', '-show_entries', 'packet=codec_type,pts_time,dts_time')['packets']
        pts = [float(p['pts_time']) for p in packets if p['codec_type'] == 'video']
        self.assertEqual(len(pts), 600)
        gaps = [b-a for a, b in zip(pts, pts[1:])]
        self.assertLess(max(gaps), .08)
        self.assertGreater(min(gaps), 0)
        self.assertAlmostEqual(pts[0], (start-4) % 86400, delta=.1)
        self.assertTrue(any(p['codec_type'] == 'audio' for p in packets))

    def test_single_flight(self):
        before, results = self.camera.fetched, []
        name = f"/segment/{self.day['start']+36000}-10.ts"
        threads = [threading.Thread(target=lambda: results.append(self.get(name).status_code)) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((results, self.camera.fetched-before), ([200]*6, 1))

    def test_segment_must_match_index(self):
        self.assertEqual(self.get(f"/segment/{self.day['start']+3}-10.ts").status_code, 410)
        self.assertEqual(self.get('/segment/../../etc-10.ts').status_code, 404)
        self.assertEqual(self.get(f"/segment/{self.day['start']+9100}-10.ts").status_code, 410)

    def test_export_is_playable_and_released(self):
        a = self.day['start']+50000
        for _ in range(2):
            data = self.get(f'/download/{a}/{a+30}').data
        info = self.probe(data, '-show_entries', 'format=duration:stream=codec_name')
        self.assertEqual({s['codec_name'] for s in info['streams']}, {'h264', 'aac'})
        self.assertAlmostEqual(float(self.probe(data, '-count_packets', '-select_streams', 'v', '-show_entries',
                               'stream=nb_read_packets')['streams'][0]['nb_read_packets']), 600, delta=2)

    def test_abandoned_export_releases(self):
        a = self.day['start']+60000
        r = self.app.test_client().get(f'/download/{a}/{a+60}', headers=H, buffered=False)
        next(r.iter_encoded())
        r.close()
        self.assertEqual(self.get(f'/download/{a}/{a+10}').status_code, 200)

    def test_history_survives_camera_outage(self):
        self.camera.down = True
        try:
            self.assertEqual(self.get('/day/2026-12-27').json['error'], 'offline')
            r = self.get(f"/segment/{self.day['start']+70000}-10.ts")
            self.assertEqual((r.status_code, r.json['error']), (503, 'offline'))
            self.assertIn('Retry-After', r.headers)
            self.assertEqual(len(self.get('/day/2026-12-28').json['spans']), 2)
        finally:
            self.camera.down, self.camera.retry_at = False, 0


def frame_hashes(data):
    """(slice-NAL md5, pts ticks, key) for every video access unit in a TS."""
    frames, _ = media_mod._parse_video(data, normalize=False)
    out = []
    for frame in frames:
        slices = [n for n in media_mod._split_nals(frame['payload'])
                  if (n[0] & 0x1f) in (1, 5)]
        digest = hashlib.md5(b''.join(slices)).hexdigest() if slices else None
        out.append((digest, frame['pts'], frame['key']))
    return out


class JoinTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def check_joins(self, mode, base):
        camera = FakeCamera(mode=mode)
        cache = Cache(self.dir.name+'/'+mode, 64*1024**2, sweep_every=0)
        m = Media(camera, cache)
        pieces = [Piece(base+10*i, 10) for i in range(4)]
        segments = []
        for piece in pieces:
            handle = m.segment(piece)
            segments.append(handle.read())
            handle.close()
        ref_video, _, _ = camera._chunk(base, base+40)
        ref_hashes = [h for h, _, _ in frame_hashes(ref_video)]
        positions = {h: i for i, h in enumerate(ref_hashes)}
        self.assertEqual(len(positions), len(ref_hashes))
        all_pts = []
        for index, data in enumerate(segments):
            frames = frame_hashes(data)
            self.assertTrue(frames)
            indices = [positions[h] for h, _, _ in frames]
            # Every segment is a contiguous, duplicate-free slice of the source.
            self.assertEqual(indices, list(range(indices[0], indices[0]+len(indices))))
            if index:
                self.assertEqual(prev_end+1, indices[0])  # no skipped frame at join
            prev_end = indices[-1]
            pts = [p for _, p, _ in frames]
            self.assertTrue(all(b > a for a, b in zip(pts, pts[1:])))
            all_pts.extend(pts)
        self.assertTrue(all(b > a for a, b in zip(all_pts, all_pts[1:])))
        self.assertEqual(len(all_pts), len(set(h for data in segments for h, _, _ in frame_hashes(data))))
        # Audio is cut to the video duration (AAC framing/padding explains ~0.1 s).
        for data in segments:
            path = self.dir.name+'/seg.ts'
            Path(path).write_bytes(data)
            info = json.loads(subprocess.run(
                ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,duration',
                 '-of', 'json', path], check=True, capture_output=True).stdout)
            durations = {s['codec_type']: float(s.get('duration') or 0) for s in info['streams']}
            self.assertLess(abs(durations['audio']-durations['video']), .25)
        return m, pieces

    def test_day_chunks_join_exactly(self):
        base = day_bounds('20261228')[0]+8*3600
        m, pieces = self.check_joins('day', base)
        self.assertTrue(all(m._seg_by_start[p.start]['duration_ticks'] == 10*90000 for p in pieces))

    def test_night_chunks_join_exactly_with_variable_durations(self):
        d0 = day_bounds('20261228')[0]
        base = d0+8*3600
        # Real night phase includes a request boundary exactly on a keyframe;
        # fake keys are 1+2.8k, so pick base where base+30 hits one of them.
        base += (13-base) % 14
        m, pieces = self.check_joins('night', base)
        durations = [m._seg_by_start[p.start]['duration_ticks']/90000 for p in pieces]
        self.assertTrue(any(abs(d-10) > .1 for d in durations))
        starts = [m._seg_by_start[p.start]['start_ticks']/90000 for p in pieces]
        self.assertTrue(all(b > a for a, b in zip(starts, starts[1:])))
        # Cumulative timeline error stays bounded by one GOP, rather than drifting.
        for piece, start in zip(pieces, starts):
            self.assertLess(abs(start-piece.start % 86400), 3.0)


class SlowLinkTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.base = day_bounds('20261228')[0]+9*3600

    def test_slow_progressing_download_succeeds_and_reports_kbps(self):
        camera = FakeCamera()
        camera.STALL_TIMEOUT = 0.15   # every gap is shorter than the stall timeout
        camera.MEDIA_TIMEOUT = 8
        camera.chunk_size = 16384
        camera.chunk_delay = 0.03
        result, error = [], []
        def run():
            try:
                result.append(camera.clip(self.base, self.base+10))
            except Exception as exc:
                error.append(exc)
        import threading as th
        worker = th.Thread(target=run)
        worker.start()
        seen_kbps = 0
        for _ in range(300):
            status = camera.status()
            seen_kbps = max(seen_kbps, status['kbps'])
            if seen_kbps > 0 and camera.active:
                break
            time.sleep(.02)
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(error, [])
        self.assertTrue(result and result[0][0])
        self.assertGreater(seen_kbps, 0)
        self.assertEqual(camera.logins, 1)
        self.assertIsNotNone(camera.client)
        self.assertIn(camera.status()['state'], ('ok', 'slow'))

    def test_stall_retries_and_keeps_control_session_slow(self):
        camera = FakeCamera()
        camera.STALL_TIMEOUT = 0.15
        camera.MEDIA_TIMEOUT = 4
        camera.chunk_size = 65536
        camera.chunk_delay = 0.005
        camera.stall_once = True
        video, audio, codec = camera.clip(self.base, self.base+10)
        self.assertTrue(video)
        self.assertTrue(audio)
        status = camera.status()
        self.assertEqual(camera.logins, 1)
        self.assertIsNotNone(camera.client)
        self.assertEqual(status['state'], 'slow')
        self.assertEqual(status['logins'], 1)

    def test_repeated_stall_is_slow_not_offline(self):
        camera = FakeCamera()
        camera.STALL_TIMEOUT = 0.1
        camera.MEDIA_TIMEOUT = 0.15
        camera.hang = 3
        with self.assertRaises(CameraError) as caught:
            camera.clip(self.base, self.base+10)
        self.assertEqual(caught.exception.code, 'slow')
        status = camera.status()
        self.assertEqual(status['state'], 'slow')
        self.assertEqual(status['logins'], 1)
        self.assertIsNotNone(camera.client)


class CancelTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.camera = FakeCamera()
        self.app = viewer.create_app(self.camera, self.dir.name, self.dir.name+'/c',
                                     160*1024**2, '127.0.0.1', 't.local', 'x')
        self.day = self.app.test_client().get('/day/2026-12-28', headers=H).json
        self.start = self.day['start']+8*3600

    def get(self, path):
        r = self.app.test_client().get(path, headers=H)
        r.get_data()
        r.close()
        return r

    def test_seek_cancels_slow_download_promptly(self):
        self.get(f'/vod/{self.start}.m3u8')
        self.camera.chunk_size = 8192
        self.camera.chunk_delay = 0.05
        self.camera.MEDIA_TIMEOUT = 10
        result = []
        worker = threading.Thread(target=lambda: result.append(
            self.get(f'/segment/{self.start}-10.ts').status_code))
        worker.start()
        for _ in range(300):
            if self.camera.active and self.camera.status()['kbps'] > 0:
                break
            time.sleep(.02)
        began = time.monotonic()
        self.assertEqual(self.get(f'/vod/{self.start+100}.m3u8').status_code, 200)
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic()-began, 2.0)
        self.assertEqual(result, [409])
        self.assertEqual(self.camera.logins, 1)
        self.assertIsNotNone(self.camera.client)
        self.camera.chunk_delay = 0
        self.assertEqual(self.get(f'/segment/{self.start+100}-10.ts').status_code, 200)
        self.assertEqual(self.camera.active, 0)

    def test_far_seek_cancels_without_playlist(self):
        from fake import FakeCamera as Cam
        camera = Cam()
        camera.chunk_size = 8192
        camera.chunk_delay = 0.05
        camera.MEDIA_TIMEOUT = 10
        old, new = [], []
        def run(target, start):
            try:
                target.append(('ok', camera.clip(start, start+10)[0][:1]))
            except CameraError as exc:
                target.append(('err', exc.code))
        first = threading.Thread(target=run, args=(old, self.start))
        first.start()
        for _ in range(300):
            if camera.active and camera.status()['kbps'] > 0:
                break
            time.sleep(.02)
        began = time.monotonic()
        camera.chunk_delay = 0
        second = threading.Thread(target=run, args=(new, self.start+1000))
        second.start()
        first.join(3)
        second.join(5)
        self.assertEqual(old, [('err', 'superseded')])
        self.assertEqual(new[0][0], 'ok')
        self.assertLess(time.monotonic()-began, 4.0)
        self.assertEqual(camera.logins, 1)
        self.assertEqual(camera.active, 0)

    def test_sequential_lookahead_is_not_cancelled(self):
        self.get(f'/vod/{self.start}.m3u8')
        self.camera.chunk_size = 16384
        self.camera.chunk_delay = 0.01
        self.camera.MEDIA_TIMEOUT = 10
        results = {}
        first = threading.Thread(target=lambda: results.update(
            first=self.get(f'/segment/{self.start}-10.ts').status_code))
        first.start()
        for _ in range(300):
            if self.camera.active and self.camera.status()['kbps'] > 0:
                break
            time.sleep(.02)
        second = threading.Thread(target=lambda: results.update(
            second=self.get(f'/segment/{self.start+10}-10.ts').status_code))
        second.start()
        first.join(5)
        second.join(5)
        self.assertEqual(results, {'first': 200, 'second': 200})
        self.assertEqual(self.camera.logins, 1)
        self.assertEqual(self.camera.active, 0)


class UserPoolTests(unittest.TestCase):
    def test_employed_is_busy_and_backs_off_without_relogin(self):
        self.assertEqual(classify(Exception(
            'Error: USER_ID_EMPLOYED, Response: {"method": "getUserID", "result": {}, "error_code": -71102}')),
            'busy')
        camera = FakeCamera()
        camera.employed = 3
        def attempt():
            camera.last_call = time.monotonic()-2
            return camera.day('2026-12-28')
        with self.assertRaises(CameraError) as first:
            attempt()
        self.assertEqual(first.exception.code, 'busy')
        self.assertAlmostEqual(first.exception.retry, 15, delta=1)
        self.assertEqual((camera.state, camera.logins, camera.failures), ('busy', 1, 0))
        client = camera.client
        self.assertIsNotNone(client)
        # Requests during the back-off do not call getUserID again.
        with self.assertRaises(CameraError) as second:
            attempt()
        self.assertEqual(second.exception.code, 'busy')
        self.assertEqual(camera.employed, 2)
        # Listing days does not need a user ID and must not clear the back-off.
        self.assertTrue(camera.days('20261201', '20261228'))
        self.assertEqual((camera.state, camera.employed, camera.logins), ('busy', 2, 1))
        for expected in (30, 60):
            camera.retry_at = time.monotonic()-1
            with self.assertRaises(CameraError) as caught:
                attempt()
            self.assertEqual(caught.exception.code, 'busy')
            self.assertAlmostEqual(caught.exception.retry, expected, delta=1)
            self.assertEqual((camera.logins, camera.failures), (1, 0))
        camera.retry_at = time.monotonic()-1
        self.assertTrue(camera.day('2026-12-28')[0])
        self.assertEqual((camera.state, camera.logins, camera.failures), ('ok', 1, 0))
        self.assertIs(camera.client, client)
        self.assertFalse(client.closed)

    def test_close_closes_client_and_loop(self):
        camera = FakeCamera()
        camera.day('2026-12-28')
        client = camera.client
        camera.close()
        self.assertIsNone(camera.client)
        self.assertTrue(client.closed)
        self.assertFalse(camera.loop.is_running())


class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fake import _preview_master
        _preview_master()  # generate the master off the camera loop, once

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.camera = FakeCamera()
        self.camera.preview_speed = 30.0
        self.live = Live(
            self.camera, self.dir.name + '/live',
            IDLE_TIMEOUT=3.0, FIRST_SEGMENT_TIMEOUT=8.0,
            BACKOFF_BASE=0.05, BACKOFF_MAX=0.15, POLL=0.05, STALL_TIMEOUT=0.3)
        self.addCleanup(self.live.close)
        self.app = viewer.create_app(self.camera, self.dir.name, self.dir.name + '/c',
                                     160 * 1024 ** 2, '127.0.0.1', 't.local', 'x', live=self.live)

    def get(self, path):
        r = self.app.test_client().get(path, headers=H)
        r.get_data()
        r.close()
        return r

    def wait_segment(self, stream, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stream.has_segment():
                return True
            time.sleep(0.05)
        return False

    def wait_idle(self, stream, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stream.snapshot()['state'] == 'idle':
                return True
            time.sleep(0.05)
        return False

    def probe_streams(self, data):
        path = self.dir.name + '/live.ts'
        Path(path).write_bytes(data)
        info = json.loads(subprocess.run(
            ['ffprobe', '-v', 'error', '-of', 'json', '-show_entries',
             'stream=codec_type,codec_name', path], check=True, capture_output=True).stdout)
        return {s['codec_name'] for s in info['streams']}

    def test_start_serves_playable_hls(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        self.assertTrue(stream.dir.is_relative_to(Path(self.dir.name)))
        r = self.get('/live/sd/index.m3u8')
        self.assertEqual(r.status_code, 200)
        text = r.text
        self.assertIn('#EXT-X-INDEPENDENT-SEGMENTS', text)
        self.assertNotIn('#EXT-X-ENDLIST', text)
        import re
        names = re.findall(r'(seg\d+\.ts)', text)
        self.assertTrue(names)
        data = self.get('/live/sd/' + names[0]).data
        self.assertEqual(self.probe_streams(data), {'h264', 'aac'})
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-c:v', 'copy', '-an',
                              '-f', 'h264', 'pipe:1'], input=data, check=True, capture_output=True).stdout
        kinds = {raw[m.end()] & 31 for m in re.finditer(b'\0\0\1', raw)}
        self.assertIn(5, kinds)
        self.assertNotIn(6, kinds)  # browsers reject the camera's malformed SEI

    def test_shared_by_two_viewers_uses_one_preview(self):
        stream = self.live.touch('sd')
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.get('/live/sd/index.m3u8').status_code))
                   for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results, [200, 200])
        self.assertEqual(self.camera.preview_count, 1)

    def test_idle_stop_releases_preview_and_files(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        self.assertEqual(self.camera.preview_active, 1)
        with stream.lock:
            stream.last_used = time.monotonic() - 5
        self.assertTrue(self.wait_idle(stream))
        deadline = time.monotonic() + 3
        while self.camera.preview_active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.camera.preview_active, 0)
        self.assertEqual(list(stream.dir.glob('seg*.ts')), [])
        self.assertEqual(self.child_ffmpeg(), [])

    @staticmethod
    def child_ffmpeg():
        found = []
        for entry in os.listdir('/proc'):
            if not entry.isdigit():
                continue
            try:
                stat = Path(f'/proc/{entry}/stat').read_text()
                ppid = int(stat.rsplit(')', 1)[1].split()[1])
                if ppid != os.getpid():
                    continue
                cmd = Path(f'/proc/{entry}/cmdline').read_bytes().decode(errors='replace')
                if 'ffmpeg' in cmd:
                    found.append(cmd[:80])
            except (OSError, IndexError, ValueError):
                pass
        return found

    def test_normal_preview_end_reconnects_with_backoff(self):
        self.live.IDLE_TIMEOUT = 4.0
        self.live.BACKOFF_BASE = 0.15
        self.live.BACKOFF_MAX = 0.6
        self.camera.preview_end = True
        stream = self.live.touch('sd')
        deadline = time.monotonic() + 8
        while len(self.camera.preview_starts) < 5 and time.monotonic() < deadline:
            with stream.lock:
                stream.last_used = time.monotonic()
            if self.camera.preview_starts:
                self.assertNotEqual(stream.snapshot()['state'], 'idle')
            time.sleep(0.02)
        starts = self.camera.preview_starts[:5]
        self.assertEqual(len(starts), 5, 'preview did not keep reconnecting')
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertGreater(gaps[0], 0.10)
        self.assertGreater(gaps[1], gaps[0] * 1.4)
        self.assertGreater(gaps[2], gaps[1] * 1.4)
        self.assertGreater(gaps[3], 0.45)
        self.assertLess(gaps[3], 0.85)
        time.sleep(0.05)
        snapshot = stream.snapshot()
        self.assertEqual(snapshot['state'], 'reconnecting')
        self.assertIsNone(snapshot['error'])
        self.assertTrue(snapshot['watching'])

    def test_stall_reconnects_and_stays_playable(self):
        self.live.IDLE_TIMEOUT = 5.0
        self.camera.preview_stall = 1
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream, timeout=10.0))
        first = self.get('/live/sd/index.m3u8')
        self.assertEqual(first.status_code, 200)
        self.assertGreaterEqual(self.camera.preview_count, 1)
        # After the stall/restart the playlist still lists segments.
        text = first.text
        self.assertIn('seg', text)

    def test_reconnect_marks_discontinuity(self):
        self.live.IDLE_TIMEOUT = 5.0
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        first = self.get('/live/sd/index.m3u8')
        self.assertNotIn('#EXT-X-DISCONTINUITY', first.text)
        self.camera.preview_drop = 1
        # Force a drop; the producer reconnects and serves a fresh generation.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.camera.preview_count >= 2:
                break
            time.sleep(0.05)
        self.assertGreaterEqual(self.camera.preview_count, 2)
        self.assertTrue(self.wait_segment(stream, timeout=10.0))
        second = self.get('/live/sd/index.m3u8')
        self.assertIn('#EXT-X-DISCONTINUITY', second.text)
        # Players need the sequence to keep rising, even across a reconnect.
        number = lambda text: int(text.split('#EXT-X-MEDIA-SEQUENCE:')[1].split()[0])
        self.assertGreater(number(second.text), number(first.text))

    def test_nonzero_error_code_is_reported(self):
        self.camera.preview_error = -52405
        stream = self.live.touch('sd')
        r = self.get('/live/sd/index.m3u8')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json['error'], 'busy')

    def test_camera_offline_reported_without_login(self):
        self.camera.down, self.camera.retry_at, self.camera.failures = True, 0, 0
        stream = self.live.touch('sd')
        r = self.get('/live/sd/index.m3u8')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json['error'], 'offline')
        self.assertEqual(self.camera.logins, 0)

    def test_offline_recovers_on_retry(self):
        self.camera.down, self.camera.retry_at, self.camera.failures = True, 0, 0
        stream = self.live.touch('sd')
        r = self.get('/live/sd/index.m3u8')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json['error'], 'offline')
        self.camera.down = False
        deadline = time.monotonic() + 5
        r = None
        while time.monotonic() < deadline:
            r = self.get('/live/sd/index.m3u8')
            if r.status_code == 200:
                break
            time.sleep(0.1)
        self.assertEqual(r.status_code, 200, r.data[:200])
        self.assertTrue(stream.has_playlist())

    def test_auth_backoff_single_login_attempt(self):
        self.camera.badauth = True
        stream = self.live.touch('sd')
        r = self.get('/live/sd/index.m3u8')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json['error'], 'auth')
        self.assertEqual(self.camera.tries, 1)
        self.assertEqual(self.camera.logins, 0)
        self.camera.badauth = False

    def test_size_cap_stops_stream(self):
        self.live.MAX_BYTES = 100 * 1024
        stream = self.live.touch('sd')
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            snap = stream.snapshot()
            if snap['state'] == 'error' and snap['error'] == 'api':
                break
            time.sleep(0.05)
        self.assertEqual(stream.snapshot()['state'], 'error')
        self.assertEqual(list(stream.dir.glob('seg*.ts')), [])
        self.assertEqual(self.camera.preview_active, 0)

    def test_filename_and_quality_validation(self):
        self.assertEqual(self.get('/live/bogus/index.m3u8').status_code, 404)
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        self.assertEqual(self.get('/live/sd/evil.ts').status_code, 404)
        self.assertEqual(self.get('/live/sd/index.m3u8').status_code, 200)
        r = self.app.test_client().get('/live/sd/..%2F..%2Fetc.ts', headers=H)
        self.assertEqual(r.status_code, 404)

    def test_access_checks(self):
        client = self.app.test_client()
        self.assertEqual(client.get('/live/sd/index.m3u8').status_code, 403)
        self.assertEqual(client.get('/live/sd/index.m3u8', headers={**H, 'X-MW-Origin': 'no'}).status_code, 403)
        self.assertEqual(client.get('/live/sd/index.m3u8', environ_base={'REMOTE_ADDR': '1.2.3.4'}, headers=H).status_code, 403)

    def test_twenty_start_stop_cycles_leave_no_leaks(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        self.assertTrue(self.wait_idle(stream))  # end the first run
        baseline_threads = threading.active_count()
        for _ in range(20):
            with stream.lock:
                stream.last_used = time.monotonic()
            self.assertTrue(self.wait_segment(stream, timeout=4.0))
            with stream.lock:
                stream.last_used = time.monotonic() - 5
            self.assertTrue(self.wait_idle(stream, timeout=4.0))
        self.assertEqual(self.camera.preview_active, 0)
        self.assertEqual(list(stream.dir.glob('seg*.ts')), [])
        self.assertLessEqual(threading.active_count(), baseline_threads + 1)

    def test_recording_plays_while_live_runs(self):
        day = self.app.test_client().get('/day/2026-12-28', headers=H).json
        start = day['start'] + 8 * 3600
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_segment(stream))
        # A recording download proceeds while the live preview streams.
        r = self.get(f'/segment/{start}-10.ts')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.probe_streams(r.data), {'h264', 'aac'})
        self.assertEqual(self.camera.preview_active, 1)
        self.assertEqual(self.camera.logins, 1)


def _box(kind, payload):
    return (len(payload) + 8).to_bytes(4, 'big') + kind + payload


def _fullbox(kind, flags, payload, version=0):
    return _box(kind, bytes([version]) + flags.to_bytes(3, 'big') + payload)


def _synthetic_init(with_audio=True):
    def trak(track_id, handler, avcc=None):
        tkhd = _box(b'tkhd', bytes(12) + track_id.to_bytes(4, 'big') + bytes(64))
        hdlr = _box(b'hdlr', bytes(8) + handler + bytes(12))
        children = hdlr
        if avcc is not None:
            sample = _box(b'avc1', bytes(78) + _box(b'avcC', avcc))
            stsd = _box(b'stsd', bytes(8) + sample)
            children += _box(b'minf', _box(b'stbl', stsd))
        return _box(b'trak', tkhd + _box(b'mdia', children))
    moov = trak(1, b'vide', bytes([1, 0x42, 0xC0, 0x1E, 0xFF]))
    if with_audio:
        moov += trak(2, b'soun')
    return _box(b'ftyp', b'isom\0\0\0\0isom') + _box(b'moov', moov)


def _moof(track_id, flags=None, trun_flags=0, sample_flags=(), first=None,
          default_flags=None):
    tfhd = bytearray([0]) + bytes(3)
    if default_flags is not None:
        tfhd[3] = 0x20
    tfhd += track_id.to_bytes(4, 'big')
    if default_flags is not None:
        tfhd += default_flags.to_bytes(4, 'big')
    trun = bytearray([0]) + trun_flags.to_bytes(3, 'big')
    trun += len(sample_flags or (first is not None and [1]) or [0]).to_bytes(4, 'big')
    if trun_flags & 0x000004 and first is not None:
        trun += first.to_bytes(4, 'big')
    for value in sample_flags:
        trun += value.to_bytes(4, 'big')
    return _box(b'moof', _box(b'traf', _box(b'tfhd', bytes(tfhd)) + _box(b'trun', bytes(trun))))


class Mp4ParsingTests(unittest.TestCase):
    def test_boxes_extended_size_and_split_stream(self):
        payload = b'abcd'
        extended = ((1).to_bytes(4, 'big') + b'free'
                    + (len(payload) + 16).to_bytes(8, 'big') + payload)
        boxes = list(iter_boxes(_box(b'ftyp', b'x') + extended))
        self.assertEqual([(kind, body) for kind, body, _ in boxes],
                         [(b'ftyp', b'x'), (b'free', payload)])
        self.assertEqual(list(iter_boxes(extended[:19])), [])

        init = _synthetic_init()
        self.assertEqual(parse_init(init)['video_tracks'], {1})
        self.assertTrue(parse_init(init)['has_audio'])
        self.assertEqual(codec_string(init), 'avc1.42C01E,mp4a.40.2')
        self.assertEqual(codec_string(_synthetic_init(False)), 'avc1.42C01E')

        stream = Mp4Stream()
        data = (init + _moof(1, trun_flags=0x400, sample_flags=[0x02000000])
                + _box(b'mdat', b'frame'))
        events = []
        for byte in data:
            events.extend(stream.feed(bytes([byte])))
        self.assertEqual([(kind, key) for kind, _, key in events],
                         [('init', False), ('fragment', True)])
        self.assertEqual(events[1][1], _moof(
            1, trun_flags=0x400, sample_flags=[0x02000000]) + _box(b'mdat', b'frame'))

    def test_keyframe_detection_uses_video_sample_flags(self):
        key = _moof(1, trun_flags=0x400, sample_flags=[0x02000000])
        nonkey = _moof(1, trun_flags=0x400, sample_flags=[0x01010000])
        audio_key = _moof(2, trun_flags=0x400, sample_flags=[0x02000000])
        default_key = _moof(1, default_flags=0x02000000)
        default_nonkey = _moof(1, default_flags=0x01010000)
        first_key = _moof(1, trun_flags=0x000004, sample_flags=[0x01010000], first=0x02000000)
        self.assertTrue(fragment_has_video_keyframe(key, {1}))
        self.assertFalse(fragment_has_video_keyframe(nonkey, {1}))
        self.assertFalse(fragment_has_video_keyframe(audio_key, {1}))
        self.assertTrue(fragment_has_video_keyframe(default_key, {1}))
        self.assertFalse(fragment_has_video_keyframe(default_nonkey, {1}))
        self.assertTrue(fragment_has_video_keyframe(first_key, {1}))


class LiveStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fake import _preview_master
        _preview_master()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.camera = FakeCamera()
        self.camera.preview_speed = 5.0
        self.live = Live(
            self.camera, self.dir.name + '/live',
            IDLE_TIMEOUT=3.0, FIRST_SEGMENT_TIMEOUT=8.0,
            BACKOFF_BASE=0.05, BACKOFF_MAX=0.15, POLL=0.05, STALL_TIMEOUT=0.8)
        self.live.SUBSCRIBER_FRAGMENTS = 1024
        self.addCleanup(self.live.close)
        self.app = viewer.create_app(self.camera, self.dir.name, self.dir.name + '/c',
                                     160 * 1024 ** 2, '127.0.0.1', 't.local', 'x', live=self.live)

    def wait_media(self, stream, timeout=6.0, fragments=1):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stream.init_segment is not None and len(stream.gop) >= fragments:
                return True
            time.sleep(0.01)
        return False

    def child_ffmpeg(self):
        return LiveTests.child_ffmpeg()

    def test_stream_route_headers_access_and_disconnect(self):
        client = self.app.test_client()
        self.assertEqual(client.get('/live/sd/stream.mp4').status_code, 403)
        self.assertEqual(client.get('/live/sd/stream.mp4',
                                    headers={**H, 'X-MW-Origin': 'no'}).status_code, 403)
        self.assertEqual(client.get('/live/sd/stream.mp4',
                                    environ_base={'REMOTE_ADDR': '1.2.3.4'},
                                    headers=H).status_code, 403)
        self.assertEqual(client.get('/live/hd/stream.mp4', headers=H).status_code, 404)
        response = client.get('/live/sd/stream.mp4', headers=H, buffered=False)
        self.assertEqual(response.status_code, 200)
        ctype = response.headers['Content-Type']
        self.assertTrue(ctype.startswith('video/mp4; codecs="avc1.'), ctype)
        self.assertIn(',mp4a.40.2"', ctype)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        first = next(response.response)
        if isinstance(first, str):
            first = first.encode()
        self.assertIn(b'ftyp', first)
        self.assertIn(b'moov', first)
        self.assertEqual(response.headers['Content-Type'],
                         f'video/mp4; codecs="{codec_string(first)}"')
        response.close()
        deadline = time.monotonic() + 1.0
        while self.live.streams['sd'].subscribers and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.live.streams['sd'].subscribers), 0)

    def test_late_joiner_starts_on_keyframe_and_decodes_audio_video(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=12))
        before = time.monotonic()
        subscriber, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        self.assertIsNotNone(subscriber)
        self.assertLess(time.monotonic() - before, 0.5)
        info = parse_init(subscriber.init)
        self.assertIn(1, info['video_tracks'])
        self.assertTrue(info['has_audio'])
        self.assertTrue(fragment_has_video_keyframe(
            subscriber.initial[0], info['video_tracks']))
        chunks = [subscriber.init, *subscriber.initial]
        for _ in range(8):
            chunk = subscriber.get(2.0)
            self.assertIsInstance(chunk, bytes)
            chunks.append(chunk)
        path = self.dir.name + '/late.mp4'
        Path(path).write_bytes(b''.join(chunks))
        info = json.loads(subprocess.run(
            ['ffprobe', '-v', 'error', '-of', 'json', '-show_entries',
             'stream=codec_name:packet=codec_type,flags,pts_time', path],
            check=True, capture_output=True).stdout)
        self.assertEqual({s['codec_name'] for s in info['streams']}, {'h264', 'aac'})
        video_packets = [p for p in info['packets'] if p['codec_type'] == 'video']
        self.assertTrue(video_packets)
        self.assertIn('K', video_packets[0]['flags'])
        video_pts = [float(p['pts_time']) for p in video_packets]
        self.assertTrue(all(b > a for a, b in zip(video_pts, video_pts[1:])), video_pts)
        decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'null', '-'],
                                 capture_output=True)
        self.assertEqual(decoded.returncode, 0, decoded.stderr.decode()[:500])
        stream.release(subscriber)

    def test_slow_subscriber_dropped_fast_continues(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=4))
        fast, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        self.live.SUBSCRIBER_FRAGMENTS = 4
        slow, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        received = 0
        deadline = time.monotonic() + 4.0
        while not slow.dropped and time.monotonic() < deadline:
            chunk = fast.get(0.2)
            self.assertIsInstance(chunk, bytes)
            received += 1
            stream.keepalive()
        self.assertTrue(slow.dropped)
        self.assertTrue(slow.closed)
        self.assertNotIn(slow, stream.subscribers)
        self.assertGreaterEqual(stream.dropped, 1)
        self.assertGreater(received, 0)
        self.assertIn(fast, stream.subscribers)
        self.assertIsInstance(fast.get(1.0), bytes)
        stream.release(fast)

    def test_subscriber_cap_four_and_release(self):
        self.assertEqual(self.live.MAX_SUBSCRIBERS, 4)
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=2))
        subscribers = []
        for _ in range(4):
            subscriber, error = stream.subscribe(2.0)
            self.assertIsNone(error)
            subscribers.append(subscriber)
        extra, error = stream.subscribe(0.5)
        self.assertIsNone(extra)
        self.assertEqual(error, 'full')
        self.assertEqual(self.app.test_client().get(
            '/live/sd/stream.mp4', headers=H).status_code, 503)
        stream.release(subscribers.pop())
        replacement, error = stream.subscribe(1.0)
        self.assertIsNone(error)
        self.assertIsNotNone(replacement)
        stream.release(replacement)
        for subscriber in subscribers:
            stream.release(subscriber)

    def test_restart_ends_old_response_and_serves_new_one(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=4))
        subscriber, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        self.camera.preview_drop = 1
        deadline = time.monotonic() + 5.0
        closed = False
        while time.monotonic() < deadline:
            chunk = subscriber.get(0.2)
            if chunk is CLOSED:
                closed = True
                break
            stream.keepalive()
        self.assertTrue(closed, 'old response did not end on producer restart')
        self.assertTrue(subscriber.closed)
        self.assertNotIn(subscriber, stream.subscribers)
        deadline = time.monotonic() + 6.0
        fresh = None
        while time.monotonic() < deadline:
            fresh, error = stream.subscribe(0.5)
            if fresh is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(fresh, error)
        self.assertNotEqual(fresh, subscriber)
        self.assertIsNotNone(fresh.init)
        self.assertTrue(fresh.initial)
        stream.release(fresh)

    def test_connected_subscriber_touch_and_idle_stop_releases_ffmpeg(self):
        self.live.IDLE_TIMEOUT = 0.8
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=2))
        subscriber, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        for _ in range(12):
            stream.keepalive()
            time.sleep(0.1)
        self.assertEqual(self.camera.preview_active, 1)
        self.assertEqual(stream.snapshot()['state'], 'live')
        stream.release(subscriber)
        with stream.lock:
            stream.last_used = time.monotonic() - 5
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and stream.snapshot()['state'] != 'idle':
            time.sleep(0.05)
        self.assertEqual(stream.snapshot()['state'], 'idle')
        deadline = time.monotonic() + 3.0
        while self.camera.preview_active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.camera.preview_active, 0)
        self.assertEqual(self.child_ffmpeg(), [])

    def test_close_ends_responses_and_leaves_no_ffmpeg(self):
        stream = self.live.touch('sd')
        self.assertTrue(self.wait_media(stream, fragments=2))
        subscriber, error = stream.subscribe(2.0)
        self.assertIsNone(error)
        self.live.close()
        self.assertTrue(subscriber.closed)
        self.assertEqual(len(stream.subscribers), 0)
        deadline = time.monotonic() + 3.0
        while (self.camera.preview_active or self.child_ffmpeg()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.camera.preview_active, 0)
        self.assertEqual(self.child_ffmpeg(), [])


class LatencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fake import _preview_master
        _preview_master()

    @staticmethod
    def timescale(init):
        for kind, moov, _ in iter_boxes(init):
            if kind != b'moov':
                continue
            for kind, trak, _ in iter_boxes(moov):
                if kind != b'trak':
                    continue
                track_id = timescale = None
                for kind, box, _ in iter_boxes(trak):
                    if kind == b'tkhd':
                        track_id = int.from_bytes(box[12:16], 'big')
                    elif kind == b'mdia':
                        for child, body, _ in iter_boxes(box):
                            if child == b'mdhd':
                                offset = 20 if body[0] == 1 else 12
                                timescale = int.from_bytes(body[offset:offset + 4], 'big')
                if track_id == 1 and timescale:
                    return timescale
        return None

    @staticmethod
    def video_dts(fragment, track=1):
        for kind, moof, _ in iter_boxes(fragment):
            if kind != b'moof':
                continue
            for child, traf, _ in iter_boxes(moof):
                if child != b'traf':
                    continue
                track_id = dts = None
                for box_kind, body, _ in iter_boxes(traf):
                    if box_kind == b'tfhd':
                        track_id = int.from_bytes(body[4:8], 'big')
                    elif box_kind == b'tfdt':
                        size = 8 if body[0] == 1 else 4
                        dts = int.from_bytes(body[4:4 + size], 'big')
                if track_id == track and dts is not None:
                    return dts
        return None

    def test_sd_real_time_latency_under_one_second(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        camera = FakeCamera()
        camera.preview_speed = 1.0
        live = Live(camera, directory.name + '/live', IDLE_TIMEOUT=8.0,
                    FIRST_SEGMENT_TIMEOUT=8.0, BACKOFF_BASE=0.05,
                    BACKOFF_MAX=0.15, POLL=0.05, STALL_TIMEOUT=7.0)
        self.addCleanup(live.close)
        stream = live.touch('sd')
        subscriber, error = stream.subscribe(8.0)
        self.assertIsNone(error)
        scale = self.timescale(subscriber.init)
        self.assertTrue(scale)
        preview_start = camera.preview_starts[-1]
        samples = []
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            stream.keepalive()
            chunk = subscriber.get(0.5)
            if isinstance(chunk, bytes):
                arrived = time.monotonic()
                dts = self.video_dts(chunk)
                if dts is not None:
                    elapsed = arrived - preview_start
                    media = dts / scale
                    if elapsed > 1.5:
                        samples.append(elapsed - media)
        stream.release(subscriber)
        self.assertGreater(len(samples), 20)
        ordered = sorted(samples)
        median = ordered[len(ordered) // 2]
        self.assertLess(median, 0.5, f'median SD latency {median:.3f}s')
        self.assertLess(max(samples), 1.0, f'max SD latency {max(samples):.3f}s')


class FakeReason:
    def __init__(self, failure=False):
        self.is_failure = failure

    def __str__(self):
        return 'refused' if self.is_failure else 'success'


class FakeMessage:
    def __init__(self, topic, payload, retain=False):
        self.topic = topic
        self.payload = payload
        self.retain = retain


class FakeMqtt:
    def __init__(self, config=None):
        self.config = config
        self.on_connect = self.on_disconnect = self.on_connect_fail = self.on_message = None
        self.subscriptions = []
        self.published = []
        self.credentials = None
        self.reconnect = None
        self.connect_args = None
        self.loop_retry = None
        self.started = threading.Event()
        self.done = threading.Event()

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.reconnect = (min_delay, max_delay)

    def connect_async(self, host, port, keepalive=60):
        self.connect_args = (host, port, keepalive)
        self.started.set()

    def loop_forever(self, retry_first_connection=False):
        self.loop_retry = retry_first_connection
        self.done.wait(10)

    def subscribe(self, topic, qos=0):
        self.subscriptions.append((topic, qos))
        return 0, len(self.subscriptions)

    def disconnect(self):
        self.done.set()

    def publish(self, *args, **kwargs):
        self.published.append((args, kwargs))
        raise AssertionError('the marker subscriber must never publish')


class MarkerConfigTests(unittest.TestCase):
    def write_config(self, directory, data):
        path = Path(directory)/'mqtt'
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return path

    def test_parse_valid_and_optional_fields(self):
        config = parse_config(json.dumps({
            'host': '192.0.2.20', 'port': 1884, 'username': 'u', 'password': 'p',
            'markers': [{
                'topic': 'zigbee2mqtt/doorbell', 'field': 'action',
                'values': ['single', 'double'], 'label': 'Doorbell', 'icon': 'bell',
            }, {'topic': 'sensors/raw', 'label': 'Raw'}],
        }))
        self.assertEqual((config.host, config.port, config.username, config.password), ('192.0.2.20', 1884, 'u', 'p'))
        self.assertEqual(len(config.rules), 2)
        self.assertEqual((config.rules[0].field, config.rules[0].values), ('action', ('single', 'double')))
        self.assertEqual((config.rules[1].field, config.rules[1].values, config.rules[1].icon),
                         (None, None, 'marker'))
        self.assertNotIn("password='p'", repr(config))

    def test_malformed_config_never_echoes_password(self):
        secret = 'supersecret-value'
        bad = [
            '{"host":"h","password":"%s","markers":[' % secret,
            json.dumps({'host': '', 'password': secret, 'markers': [{'topic': 'a'}]}),
            json.dumps({'host': 'h', 'port': 0, 'password': secret, 'markers': [{'topic': 'a'}]}),
            json.dumps({'host': 'h', 'password': secret, 'markers': []}),
            json.dumps({'host': 'h', 'password': secret, 'markers': [{'topic': 'a', 'field': 'action'}]}),
            json.dumps({'host': 'h', 'password': secret,
                        'markers': [{'topic': 'a', 'field': 'action', 'values': []}]}),
            json.dumps({'host': 'h', 'password': secret, 'markers': [{'topic': 'a', 'values': ['x']}]}),
            json.dumps({'host': 'h', 'password': secret,
                        'markers': [{'topic': 'a', 'field': 'action', 'values': [{'bad': 1}]}]}),
        ]
        for text in bad:
            with self.assertRaises(ConfigError) as caught:
                parse_config(text)
            self.assertNotIn(secret, str(caught.exception))
            self.assertNotIn('h"', str(caught.exception))

    def test_topic_matching(self):
        self.assertTrue(topic_matches('zigbee2mqtt/doorbell', 'zigbee2mqtt/doorbell'))
        self.assertTrue(topic_matches('sensors/+/state', 'sensors/kitchen/state'))
        self.assertTrue(topic_matches('sensors/#', 'sensors/kitchen/state'))
        self.assertFalse(topic_matches('sensors/+/state', 'sensors/kitchen/door'))
        self.assertFalse(topic_matches('sensors/#', 'other/kitchen'))

    def test_missing_malformed_file_and_viewer_startup(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        state = Path(directory.name)/'state'
        cache = Path(directory.name)/'cache'
        state.mkdir()
        missing = Path(directory.name)/'missing-mqtt'
        app = viewer.create_app(FakeCamera(), state, cache, 1024**2, '127.0.0.1',
                                't.local', 'x', mqtt_credential=missing)
        self.assertEqual(app.markers.status(), {'state': 'disabled', 'last': None})
        app.markers.close()
        app.live.close()

        secret = 'supersecret-value'
        bad_path = self.write_config(directory.name, '{"host":"broker.invalid","password":"%s","markers":[' % secret)
        with self.assertLogs('tapo.mqtt', level='ERROR') as logs:
            app = viewer.create_app(FakeCamera(), state, cache, 1024**2, '127.0.0.1',
                                    't.local', 'x', mqtt_credential=bad_path)
        output = ''.join(logs.output)
        self.assertIn('disabled', output.lower())
        self.assertNotIn(secret, output)
        response = app.test_client().get('/status', headers={'Host': 't.local', 'X-MW-Origin': 'x'})
        payload = response.get_json()
        response.close()
        self.assertEqual(payload['mqtt'], {'state': 'disabled', 'last': None})
        body = json.dumps(payload)
        self.assertNotIn(secret, body)
        self.assertNotIn('broker.invalid', body)
        response = app.test_client().get('/day/2026-12-28', headers={'Host': 't.local', 'X-MW-Origin': 'x'})
        self.assertEqual(response.status_code, 200)
        response.close()
        app.markers.close()
        app.live.close()

    def test_broker_unreachable_does_not_block_start(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        index = viewer.Index(Path(directory.name)/'index.sqlite', FakeCamera())
        path = self.write_config(directory.name, {
            'host': '127.0.0.1', 'port': free_port(), 'username': 'u', 'password': 'supersecret-value',
            'markers': [{'topic': 'zigbee2mqtt/doorbell', 'label': 'Doorbell'}],
        })
        service = MarkerService(index, path)
        self.addCleanup(service.close)
        started = time.monotonic()
        service.start()
        self.assertLess(time.monotonic()-started, 0.5)
        time.sleep(0.3)
        self.assertEqual(service.status()['state'], 'disconnected')
        self.assertIsNone(service.status()['last'])
        closed = time.monotonic()
        service.close()
        self.assertLess(time.monotonic()-closed, 3.0)


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.index = viewer.Index(Path(self.directory.name)/'index.sqlite', FakeCamera())
        self.config_path = Path(self.directory.name)/'mqtt'
        self.config_path.write_text(json.dumps({
            'host': '192.0.2.20', 'port': 1883, 'username': 'u', 'password': 'p',
            'markers': [
                {'topic': 'zigbee2mqtt/doorbell', 'field': 'action',
                 'values': ['single', 'double'], 'label': 'Doorbell', 'icon': 'bell'},
                {'topic': 'sensors/raw', 'label': 'Raw sensor', 'icon': 'sensor'},
                {'topic': 'ha/+/button', 'label': 'Button', 'icon': 'door'},
            ],
        }))
        self.now = [day_bounds('20261228')[0]+7200.0]

        def clock():
            return self.now[0]

        self.client = FakeMqtt()
        self.service = MarkerService(self.index, self.config_path,
                                     client_factory=lambda config: self.client, clock=clock)
        self.service.start()
        self.assertTrue(self.client.started.wait(2.0))
        self.client.on_connect(self.client, None, None, FakeReason(), None)
        self.addCleanup(self.service.close)

    def send(self, topic, payload, retain=False):
        message = FakeMessage(topic, payload if isinstance(payload, bytes) else payload.encode(), retain)
        self.client.on_message(self.client, None, message)

    def stored(self, day=None):
        day = day or dt.datetime.fromtimestamp(self.now[0], dt.timezone.utc).astimezone(
            viewer.ZoneInfo(viewer.SITE_TIMEZONE)).date().isoformat()
        return self.index.markers(day)

    def test_filtering_subscriptions_retained_and_oversize(self):
        self.assertEqual(self.service.status(), {'state': 'connected', 'last': None})
        self.assertEqual(self.client.credentials, ('u', 'p'))
        self.assertEqual(self.client.reconnect, (markers.RECONNECT_MIN, markers.RECONNECT_MAX))
        self.assertTrue(self.client.loop_retry)
        self.assertEqual({topic for topic, qos in self.client.subscriptions},
                         {'zigbee2mqtt/doorbell', 'sensors/raw', 'ha/+/button'})
        self.assertTrue(all(qos == 1 for _, qos in self.client.subscriptions))
        self.assertEqual(self.client.published, [])

        self.send('zigbee2mqtt/other', b'{"action":"single"}')
        self.send('zigbee2mqtt/doorbell', b'{"action":"other"}')
        self.send('zigbee2mqtt/doorbell', b'not json')
        self.send('zigbee2mqtt/doorbell', b'{"action":"single","pad":"' + b'x'*5000 + b'"}')
        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}', retain=True)
        self.assertEqual(self.stored(), [])

        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}')
        self.now[0] += 4
        self.send('zigbee2mqtt/doorbell', b'{"action":"double"}')
        self.now[0] += 4
        self.send('sensors/raw', b'open')
        self.now[0] += 4
        self.send('ha/hall/button', b'pressed')
        self.assertEqual([(label, icon) for _, label, icon in self.stored()],
                         [('Doorbell', 'bell'), ('Doorbell', 'bell'), ('Raw sensor', 'sensor'), ('Button', 'door')])
        self.assertIsNotNone(self.service.status()['last'])
        self.assertEqual(self.client.published, [])

        count = len(self.client.subscriptions)
        self.client.on_connect(self.client, None, None, FakeReason(), None)
        self.assertEqual(len(self.client.subscriptions), count*2)

    def test_dedupe_and_rate_bound(self):
        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}')
        self.now[0] += 1
        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}')
        self.now[0] += 1.9
        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}')
        self.assertEqual(len(self.stored()), 1)
        self.now[0] += 0.1
        self.send('zigbee2mqtt/doorbell', b'{"action":"single"}')
        self.assertEqual(len(self.stored()), 2)

        # Different marker rules do not collapse into each other.
        self.now[0] += 0.1
        self.send('sensors/raw', b'open')
        self.assertEqual(len(self.stored()), 3)

        with mock.patch.object(markers, 'RATE_LIMIT', 3), \
                mock.patch.object(markers, 'RATE_WINDOW', 60.0), \
                mock.patch.object(markers, 'DEDUPE_SECONDS', 3.0):
            service = MarkerService(self.index, self.config_path, clock=lambda: 0)
            base = day_bounds('20261228')[0]+7200
            results = [service.handle('zigbee2mqtt/doorbell', b'{"action":"single"}', now=base+i*4)
                       for i in range(4)]
            self.assertEqual([r is not None for r in results], [True, True, True, False])
            self.assertIsNotNone(service.handle('zigbee2mqtt/doorbell', b'{"action":"single"}', now=base+61))
        with mock.patch.object(markers, 'DAY_LIMIT', 2), \
                mock.patch.object(markers, 'RATE_LIMIT', 100), \
                mock.patch.object(markers, 'RATE_WINDOW', 1.0):
            service = MarkerService(self.index, self.config_path, clock=lambda: 0)
            base = day_bounds('20261228')[0]+7200
            results = [service.handle('sensors/raw', b'x', now=base+i*10) for i in range(3)]
            self.assertEqual([r is not None for r in results], [True, True, False])
            self.assertIsNotNone(service.handle('sensors/raw', b'x', now=base+86400))

    def test_retention_prunes_old_markers(self):
        now = time.time()
        old = now-31*86400
        old_day = dt.datetime.fromtimestamp(old, dt.timezone.utc).astimezone(
            viewer.ZoneInfo(viewer.SITE_TIMEZONE)).date().isoformat()
        with self.index.lock, self.index.db:
            self.index.db.execute('INSERT INTO marker VALUES(?,?,?,?)', (old_day, old, 'Old', 'marker'))
        self.assertEqual(len(self.index.markers(old_day)), 1)
        self.index.add_marker(now, 'New', 'bell')
        self.assertEqual(self.index.markers(old_day), [])

        oldest = (dt.date.fromisoformat(viewer.today())-dt.timedelta(days=viewer.KEEP_DAYS+2)).isoformat()
        with self.index.lock, self.index.db:
            self.index.db.execute('INSERT INTO marker VALUES(?,?,?,?)', (oldest, old, 'Ancient', 'marker'))
        with mock.patch.object(self.index.camera, 'day', return_value=([], [], 0)):
            self.assertIsNone(self.index.refresh(viewer.today()))
        self.assertEqual(self.index.markers(oldest), [])

    def test_api_markers_by_day_offline_and_empty_index(self):
        app = viewer.create_app(FakeCamera(), self.directory.name, self.directory.name+'/cache', 1024**2,
                                '127.0.0.1', 't.local', 'x')
        self.addCleanup(app.markers.close)
        self.addCleanup(app.live.close)
        start, _ = day_bounds('20261228')
        at = start+7200.5
        app.index.add_marker(at, 'Front <door> & bell', 'bell')
        headers = {'Host': 't.local', 'X-MW-Origin': 'x'}
        client = app.test_client()
        response = client.get('/day/2026-12-28', headers=headers)
        data = response.get_json()
        response.close()
        markers_on_day = [event for event in data['events'] if event.get('marker')]
        self.assertEqual(len(markers_on_day), 1)
        self.assertEqual(markers_on_day[0], {
            'start': at, 'end': at, 'kind': 'marker', 'marker': True,
            'label': 'Front <door> & bell', 'icon': 'bell',
        })
        self.assertEqual(data['events'], sorted(data['events'], key=lambda item: item['start']))
        response = client.get('/day/2026-12-29', headers=headers)
        other = response.get_json()
        response.close()
        self.assertEqual([event for event in other['events'] if event.get('marker')], [])
        response = client.get('/markers/2026-12-28', headers=headers)
        self.assertEqual(len(response.get_json()['markers']), 1)
        response.close()
        self.assertEqual(client.get('/markers/not-a-day', headers=headers).status_code, 400)
        status = client.get('/status', headers=headers).get_json()
        self.assertEqual(status['mqtt'], {'state': 'disabled', 'last': None})
        self.assertNotIn('192.0.2.20', json.dumps(status))

        # Markers remain visible when the camera is offline for an uncached day.
        offline_day = '2026-12-27'
        offline_start, _ = day_bounds('20261227')
        app.index.add_marker(offline_start+3600, 'Offline marker', 'bell')
        app.index.camera.down = True
        try:
            response = client.get(f'/day/{offline_day}', headers=headers)
            data = response.get_json()
            response.close()
        finally:
            app.index.camera.down, app.index.camera.retry_at = False, 0
        self.assertEqual(data['error'], 'offline')
        self.assertEqual([event['label'] for event in data['events'] if event.get('marker')],
                         ['Offline marker'])

        # Markers also work when the camera index for the day is empty.
        empty_day = '2026-12-26'
        empty_start, _ = day_bounds('20261226')
        app.index.add_marker(empty_start+1800, 'Empty index marker', 'sensor')
        with mock.patch.object(app.index.camera, 'day', return_value=([], [], 0)):
            response = client.get(f'/day/{empty_day}', headers=headers)
            data = response.get_json()
            response.close()
        self.assertEqual(data['spans'], [])
        self.assertEqual([event['label'] for event in data['events'] if event.get('marker')],
                         ['Empty index marker'])



class IndexRetentionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.index = viewer.Index(Path(self.directory.name)/'index.sqlite', FakeCamera())
        self.day = (dt.date.fromisoformat(viewer.today())-dt.timedelta(days=1)).isoformat()
        self.start, self.end = day_bounds(self.day.replace('-', ''))

    def refresh(self, recordings, events, correction=0):
        with self.index.lock, self.index.db:
            self.index.db.execute('DELETE FROM seen WHERE day=?', (self.day,))
        with mock.patch.object(self.index.camera, 'day', return_value=(recordings, events, correction)):
            return self.index.refresh(self.day)

    def rows(self, table):
        return self.index.query(f'SELECT start, stop, kind FROM {table} WHERE day=? ORDER BY start', self.day)

    def test_old_events_survive_after_clips_are_overwritten(self):
        s = self.start
        self.refresh([(s, s+86400, 'continuous')],
                     [(s+3600, s+3660, 'person'), (s+7200, s+7260, 'motion')])
        self.assertIsNone(self.refresh([(s+10800, s+86400, 'continuous')],
                                       [(s+14400, s+14460, 'person')]))
        self.assertEqual(self.rows('rec'), [(s+10800, s+86400, 'continuous')])
        self.assertEqual(self.rows('ev'), [
            (s+3600, s+3660, 'person'),
            (s+7200, s+7260, 'motion'),
            (s+14400, s+14460, 'person'),
        ])

    def test_authoritative_range_replaces_changed_and_shifted_events(self):
        s = self.start
        earliest = s+1000
        self.refresh([(earliest, s+86400, 'continuous')],
                     [(s+2000, s+2100, 'person'), (s+3000, s+3100, 'motion')], 0)
        self.refresh([(earliest, s+86400, 'continuous')],
                     [(s+2000, s+2300, 'person'), (s+3000, s+3100, 'motion')], 0)
        self.assertEqual(self.rows('ev'), [
            (s+2000, s+2300, 'person'),
            (s+3000, s+3100, 'motion'),
        ])
        self.refresh([(earliest, s+86400, 'continuous')],
                     [(s+1880, s+2180, 'person'), (s+2880, s+2980, 'motion')], 120)
        self.assertEqual(self.rows('ev'), [
            (s+1880, s+2180, 'person'),
            (s+2880, s+2980, 'motion'),
        ])
        seen = self.index.query('SELECT correction FROM seen WHERE day=?', self.day)
        self.assertEqual(seen, [(120,)])

    def test_partial_overwrite_keeps_event_straddling_earliest_clip(self):
        s = self.start
        self.refresh([(s, s+86400, 'continuous')], [(s+900, s+1100, 'person')])
        self.refresh([(s+1000, s+86400, 'continuous')], [])
        self.assertEqual(self.rows('rec'), [(s+1000, s+86400, 'continuous')])
        self.assertEqual(self.rows('ev'), [(s+900, s+1100, 'person')])

    def test_no_recordings_keeps_stored_events_but_clears_spans(self):
        s = self.start
        self.refresh([(s, s+86400, 'continuous')],
                     [(s+3600, s+3660, 'person'), (s+7200, s+7260, 'motion')])
        self.refresh([], [])
        self.assertEqual(self.rows('rec'), [])
        self.assertEqual(self.rows('ev'), [
            (s+3600, s+3660, 'person'),
            (s+7200, s+7260, 'motion'),
        ])

    def test_camera_error_keeps_recordings_and_events(self):
        s = self.start
        recordings = [(s, s+86400, 'continuous')]
        events = [(s+3600, s+3660, 'person')]
        self.refresh(recordings, events)
        with self.index.lock, self.index.db:
            self.index.db.execute('DELETE FROM seen WHERE day=?', (self.day,))
        with mock.patch.object(self.index.camera, 'day',
                               side_effect=CameraError('offline', 'down', 5)):
            error = self.index.refresh(self.day)
        self.assertEqual((error.code, error.retry), ('offline', 5))
        self.assertEqual(self.rows('rec'), recordings)
        self.assertEqual(self.rows('ev'), events)


class DayAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = viewer.create_app(FakeCamera(), self.directory.name,
                                     self.directory.name+'/cache', 1024**2,
                                     '127.0.0.1', 't.local', 'x')
        self.addCleanup(self.app.live.close)
        self.addCleanup(self.app.markers.close)
        self.day = (dt.date.fromisoformat(viewer.today())-dt.timedelta(days=1)).isoformat()
        self.start, self.end = day_bounds(self.day.replace('-', ''))

    def expire(self):
        with self.app.index.lock, self.app.index.db:
            self.app.index.db.execute('DELETE FROM seen WHERE day=?', (self.day,))

    def get_day(self, recordings, events):
        self.expire()
        with mock.patch.object(self.app.index.camera, 'day',
                               return_value=(recordings, events, 0)):
            response = self.app.test_client().get(f'/day/{self.day}', headers=H)
        data = response.get_json()
        response.close()
        return data

    def test_marks_expired_events_unavailable_without_flagging_growing_tail(self):
        s = self.start
        self.expire()
        with mock.patch.object(self.app.index.camera, 'day',
                               return_value=([(s, self.end, 'continuous')], [
                                   (s+3600, s+3660, 'person'),
                                   (s+7000, s+7400, 'motion'),
                                   (s+8500, s+8600, 'pet'),
                               ], 0)):
            self.assertIsNone(self.app.index.refresh(self.day))
        data = self.get_day(
            [(s+7200, s+8000, 'continuous'), (s+10000, s+12000, 'continuous')],
            [(s+10100, s+10160, 'person'), (s+12500, s+12560, 'motion')])
        self.assertEqual(data['spans'], [[s+7200, s+8000], [s+10000, s+12000]])
        by_start = {item['start']: item for item in data['events']}
        self.assertNotIn(s+8500, by_start)
        self.assertTrue(by_start[s+3600].get('unavailable'))
        self.assertFalse(by_start[s+7000].get('unavailable', False))
        self.assertFalse(by_start[s+10100].get('unavailable', False))
        self.assertFalse(by_start[s+12500].get('unavailable', False))

        data = self.get_day([], [])
        self.assertEqual(data['spans'], [])
        self.assertEqual([item['start'] for item in data['events']],
                         [s+3600, s+7000, s+10100, s+12500])
        self.assertTrue(all(item.get('unavailable') for item in data['events']))

    def test_today_without_listed_recording_does_not_flag_unavailable(self):
        day = viewer.today()
        now = int(time.time())
        with self.app.index.lock, self.app.index.db:
            self.app.index.db.execute('DELETE FROM seen WHERE day=?', (day,))
        with mock.patch.object(self.app.index.camera, 'day',
                               return_value=([], [(now-10, now+10, 'person')], 0)):
            response = self.app.test_client().get(f'/day/{day}', headers=H)
        data = response.get_json()
        response.close()
        self.assertEqual(data['spans'], [])
        self.assertEqual(len(data['events']), 1)
        self.assertFalse(data['events'][0].get('unavailable', False))

if __name__ == '__main__':
    unittest.main()
