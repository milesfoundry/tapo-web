"""Optional real-broker MQTT marker test against an eclipse-mosquitto container.

Requires Docker with the eclipse-mosquitto:2 image available locally. Skips
otherwise; it is not part of the network-isolated CI image run.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from fake import FakeCamera
import viewer

IMAGE = 'eclipse-mosquitto:2'


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def docker_ready():
    if not shutil.which('docker'):
        return False
    try:
        subprocess.run(['docker', 'info'], check=True, capture_output=True, timeout=10)
        subprocess.run(['docker', 'image', 'inspect', IMAGE], check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def wait_port(port, timeout=15.0):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


@unittest.skipUnless(docker_ready(), f'Docker with {IMAGE} is not available')
class MosquittoMarkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        conf = self.root/'mosquitto'
        conf.mkdir()
        (conf/'mosquitto.conf').write_text(
            'persistence false\nlistener 1883\nallow_anonymous false\n'
            'password_file /mosquitto/config/passwd\nacl_file /mosquitto/config/acl\n')
        (conf/'acl').write_text(
            'user tapo-web\ntopic read zigbee2mqtt/doorbell\n\n'
            'user publisher\ntopic write zigbee2mqtt/doorbell\n')
        for args in (['-b', '-c', '/cfg/passwd', 'tapo-web', 'viewer-pass'],
                     ['-b', '/cfg/passwd', 'publisher', 'publisher-pass']):
            subprocess.run(
                ['docker', 'run', '--rm', '--entrypoint', 'mosquitto_passwd',
                 '-v', f'{conf}:/cfg', IMAGE, *args],
                check=True, capture_output=True, timeout=60)
        os.chmod(self.root, 0o755)
        os.chmod(conf, 0o755)
        os.chmod(conf/'passwd', 0o644)
        os.chmod(conf/'acl', 0o644)
        os.chmod(conf/'mosquitto.conf', 0o644)
        self.port = free_port()
        self.name = f'tapo-mqtt-test-{os.getpid()}-{self.port}'
        self.container = None
        self.start_broker()

    def tearDown(self):
        if self.container:
            subprocess.run(['docker', 'rm', '-f', self.container], capture_output=True, timeout=30)

    def start_broker(self):
        subprocess.run(['docker', 'rm', '-f', self.name], capture_output=True, timeout=30)
        name = f'{self.name}-{int(time.monotonic()*1000)}'
        subprocess.run(
            ['docker', 'run', '-d', '--rm', '--name', name,
             '-p', f'127.0.0.1:{self.port}:1883',
             '-v', f'{self.root / "mosquitto"}:/mosquitto/config:ro', IMAGE],
            check=True, capture_output=True, timeout=60)
        self.container = name
        self.assertTrue(wait_port(self.port), 'mosquitto did not start')
        time.sleep(0.3)

    def publish(self, payload, retain=False):
        import paho.mqtt.client as mqtt
        from paho.mqtt.enums import CallbackAPIVersion
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f'e2e-pub-{os.getpid()}')
        client.username_pw_set('publisher', 'publisher-pass')
        client.connect('127.0.0.1', self.port, 30)
        client.loop_start()
        try:
            info = client.publish('zigbee2mqtt/doorbell', payload, qos=1, retain=retain)
            info.wait_for_publish(timeout=5)
        finally:
            client.disconnect()
            client.loop_stop()

    def get(self, client, path):
        response = client.get(path, headers={'Host': 't.local', 'X-MW-Origin': 'x'})
        try:
            return response.status_code, response.get_json()
        finally:
            response.close()

    def test_real_broker_publish_marker_and_reconnect(self):
        # A retained message exists before the viewer subscribes; it must be ignored.
        self.publish(b'{"action":"single"}', retain=True)
        time.sleep(0.2)
        credentials = self.root/'credentials'
        credentials.mkdir()
        (credentials/'mqtt').write_text(json.dumps({
            'host': '127.0.0.1', 'port': self.port,
            'username': 'tapo-web', 'password': 'viewer-pass',
            'markers': [{'topic': 'zigbee2mqtt/doorbell', 'field': 'action',
                         'values': ['single', 'double'], 'label': 'Doorbell', 'icon': 'bell'}],
        }))
        state = self.root/'state'
        state.mkdir()
        app = viewer.create_app(
            FakeCamera(), state, self.root/'cache', 16*1024**2,
            '127.0.0.1', 't.local', 'x', mqtt_credential=credentials/'mqtt')
        self.addCleanup(app.live.close)
        self.addCleanup(app.markers.close)
        client = app.test_client()
        deadline = time.monotonic()+15
        status = None
        while time.monotonic() < deadline:
            _, body = self.get(client, '/status')
            status = body['mqtt']
            if status['state'] == 'connected':
                break
            time.sleep(0.2)
        self.assertEqual(status['state'], 'connected', status)

        # Filtered values are ignored.
        self.publish(b'{"action":"ignored"}')
        time.sleep(1.0)
        import datetime as dt
        from zoneinfo import ZoneInfo
        day = dt.datetime.now(ZoneInfo(viewer.SITE_TIMEZONE)).date().isoformat()
        _, body = self.get(client, f'/day/{day}')
        self.assertEqual([event for event in body['events'] if event.get('marker')], [])

        self.publish(b'{"action":"single"}')
        deadline = time.monotonic()+10
        found = []
        while time.monotonic() < deadline:
            _, body = self.get(client, f'/day/{day}')
            found = [event for event in body['events'] if event.get('marker')]
            if found:
                break
            time.sleep(0.2)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['label'], found[0]['icon'], found[0]['kind']),
                         ('Doorbell', 'bell', 'marker'))
        _, status_body = self.get(client, '/status')
        self.assertIsNotNone(status_body['mqtt']['last'])
        self.assertNotIn('viewer-pass', json.dumps(status_body))
        self.assertNotIn('127.0.0.1', json.dumps(status_body))

        # Duplicate inside 3 seconds is collapsed.
        self.publish(b'{"action":"double"}')
        time.sleep(1.0)
        _, body = self.get(client, f'/day/{day}')
        self.assertEqual(len([event for event in body['events'] if event.get('marker')]), 1)

        # Broker restart: viewer disconnects, reconnects and resubscribes.
        subprocess.run(['docker', 'stop', '-t', '2', self.container], check=True, capture_output=True, timeout=30)
        deadline = time.monotonic()+10
        while time.monotonic() < deadline:
            _, body = self.get(client, '/status')
            if body['mqtt']['state'] == 'disconnected':
                break
            time.sleep(0.2)
        self.assertEqual(body['mqtt']['state'], 'disconnected')
        self.start_broker()
        deadline = time.monotonic()+15
        while time.monotonic() < deadline:
            _, body = self.get(client, '/status')
            if body['mqtt']['state'] == 'connected':
                break
            time.sleep(0.2)
        self.assertEqual(body['mqtt']['state'], 'connected')
        time.sleep(3.2)
        self.publish(b'{"action":"single"}')
        deadline = time.monotonic()+10
        while time.monotonic() < deadline:
            _, body = self.get(client, f'/day/{day}')
            found = [event for event in body['events'] if event.get('marker')]
            if len(found) >= 2:
                break
            time.sleep(0.2)
        self.assertEqual(len(found), 2)


if __name__ == '__main__':
    unittest.main()
