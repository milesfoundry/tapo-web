"""Optional MQTT event markers.

A single JSON credential (``CREDENTIALS_DIRECTORY/mqtt``) configures a
read-only MQTT subscriber. Matching messages are stored in the existing SQLite
index as point-in-time markers and shown in the viewer's events list and
timeline. Without the credential nothing is started and the viewer behaves as
before.
"""
from collections import defaultdict, deque
import datetime as dt
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import threading
import time
from zoneinfo import ZoneInfo

from camera import SITE_TIMEZONE

log = logging.getLogger('tapo.mqtt')

MAX_PAYLOAD = 4096
DEDUPE_SECONDS = 3.0
RATE_WINDOW = 60.0
RATE_LIMIT = 10
DAY_LIMIT = 1000
RECONNECT_MIN = 1
RECONNECT_MAX = 60
KEEPALIVE = 30


class ConfigError(ValueError):
    """The MQTT credential is malformed. Messages never include values."""


@dataclass(frozen=True)
class Rule:
    topic: str
    field: str | None
    values: tuple[str, ...] | None
    label: str
    icon: str


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    username: str
    password: str = field(default='', repr=False)
    rules: tuple[Rule, ...] = ()


def _clean_text(value, name, limit):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f'{name} must be a non-empty string')
    value = value.strip()
    if len(value) > limit:
        raise ConfigError(f'{name} is too long')
    return value


def _scalar_text(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return None


def parse_config(text):
    """Parse and validate the credential JSON without echoing its contents."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f'credential is not valid JSON ({exc.msg} at line {exc.lineno} column {exc.colno})') from None
    if not isinstance(data, dict):
        raise ConfigError('credential must be a JSON object')
    host = _clean_text(data.get('host'), 'host', 255)
    port = data.get('port', 1883)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError('port must be an integer between 1 and 65535')
    username = data.get('username', '')
    password = data.get('password', '')
    if username is None:
        username = ''
    if password is None:
        password = ''
    if not isinstance(username, str) or len(username) > 256:
        raise ConfigError('username must be a string')
    if not isinstance(password, str) or len(password) > 1024:
        raise ConfigError('password must be a string')
    raw_markers = data.get('markers')
    if not isinstance(raw_markers, list) or not raw_markers:
        raise ConfigError('markers must be a non-empty list')
    rules = []
    for position, raw in enumerate(raw_markers):
        where = f'markers[{position}]'
        if not isinstance(raw, dict):
            raise ConfigError(f'{where} must be an object')
        topic = _clean_text(raw.get('topic'), f'{where}.topic', 512)
        label = _clean_text(raw.get('label', 'Marker'), f'{where}.label', 128)
        icon = _clean_text(raw.get('icon', 'marker'), f'{where}.icon', 32)
        marker_field = raw.get('field')
        values = raw.get('values')
        clean_values = None
        if marker_field is not None:
            marker_field = _clean_text(marker_field, f'{where}.field', 128)
            if not isinstance(values, list) or not values:
                raise ConfigError(f'{where}.values must be a non-empty list when field is set')
            clean_values = []
            for entry in values:
                text_value = _scalar_text(entry)
                if text_value is None:
                    raise ConfigError(f'{where}.values entries must be strings or numbers')
                clean_values.append(text_value)
        elif values is not None:
            raise ConfigError(f'{where}.values requires field')
        rules.append(Rule(topic, marker_field, tuple(clean_values) if clean_values is not None else None,
                          label, icon))
    return Config(host=host, port=port, username=username, password=password, rules=tuple(rules))


def load_config(path):
    """Read a credential file. Returns None when the optional file is absent."""
    path = Path(path)
    try:
        if not path.exists():
            return None
        text = path.read_text(encoding='utf-8')
    except OSError as exc:
        raise ConfigError(f'cannot read credential file ({exc.strerror or exc.__class__.__name__})') from None
    except UnicodeDecodeError:
        raise ConfigError('credential file is not valid UTF-8') from None
    return parse_config(text)


def topic_matches(subscription, topic):
    """MQTT topic filter matching for configured subscriptions."""
    if subscription == topic:
        return True
    sub_parts = subscription.split('/')
    topic_parts = topic.split('/')
    for index, part in enumerate(sub_parts):
        if part == '#':
            return index == len(sub_parts)-1
        if index >= len(topic_parts):
            return False
        if part != '+' and part != topic_parts[index]:
            return False
    return len(sub_parts) == len(topic_parts)


def _match(rule, topic, payload):
    if not topic_matches(rule.topic, topic):
        return False
    if len(payload) > MAX_PAYLOAD:
        return False
    if rule.field is None:
        return True
    try:
        document = json.loads(payload.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(document, dict) or rule.field not in document:
        return False
    value = _scalar_text(document[rule.field])
    return value is not None and value in rule.values


def _iso(epoch):
    if epoch is None:
        return None
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class MarkerService:
    """Subscribes to configured MQTT topics and records markers in the index."""

    def __init__(self, index, path=None, *, client_factory=None, clock=time.time):
        self.index = index
        self._client_factory = client_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._config = None
        self._rules = ()
        self._state = 'disabled'
        self._last = None
        self._client = None
        self._thread = None
        self._stop = threading.Event()
        self._recent = defaultdict(deque)
        self._dedupe = {}
        self._day_counts = {}
        if path is not None:
            try:
                config = load_config(path)
            except ConfigError as exc:
                log.error('MQTT markers disabled: %s', exc)
                config = None
            if config is not None:
                self._config = config
                self._rules = config.rules
                self._state = 'disconnected'

    @property
    def enabled(self):
        return self._config is not None

    def status(self):
        with self._lock:
            return {'state': self._state, 'last': _iso(self._last)}

    def start(self):
        if not self.enabled:
            return
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name='mqtt-markers', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        with self._lock:
            client = self._client
            thread = self._thread
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._state = 'disabled' if not self.enabled else 'disconnected'

    def _make_client(self):
        if self._client_factory is not None:
            return self._client_factory(self._config)
        try:
            import paho.mqtt.client as mqtt
            from paho.mqtt.enums import CallbackAPIVersion
        except ImportError:
            raise RuntimeError('paho-mqtt is not installed') from None
        return mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f'tapo-web-{os.getpid()}',
                           protocol=mqtt.MQTTv311, clean_session=True)

    def _run(self):
        try:
            client = self._make_client()
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_connect_fail = self._on_connect_fail
            client.on_message = self._on_message
            client.reconnect_delay_set(min_delay=RECONNECT_MIN, max_delay=RECONNECT_MAX)
            with self._lock:
                self._client = client
            config = self._config
            if config.username:
                client.username_pw_set(config.username, config.password or None)
            client.connect_async(config.host, config.port, keepalive=KEEPALIVE)
            client.loop_forever(retry_first_connection=True)
        except Exception as exc:
            if not self._stop.is_set():
                log.error('MQTT markers stopped: %s', exc.__class__.__name__)
        finally:
            with self._lock:
                self._state = 'disabled' if not self.enabled else 'disconnected'

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        failed = getattr(reason_code, 'is_failure', None)
        if failed is None:
            failed = bool(reason_code)
        if failed:
            log.warning('MQTT broker refused the connection (%s)', reason_code)
            with self._lock:
                self._state = 'disconnected'
            return
        topics = sorted({rule.topic for rule in self._rules})
        for topic in topics:
            client.subscribe(topic, qos=1)
        with self._lock:
            self._state = 'connected'
        log.info('MQTT markers connected (%d topic%s subscribed, QoS 1)', len(topics), '' if len(topics) == 1 else 's')

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties=None):
        with self._lock:
            self._state = 'disconnected' if self.enabled else 'disabled'
        if not self._stop.is_set():
            log.warning('MQTT broker disconnected; retrying')

    def _on_connect_fail(self, client, userdata):
        with self._lock:
            self._state = 'disconnected'

    def _on_message(self, client, userdata, message):
        try:
            self.handle(message.topic, message.payload, retained=bool(getattr(message, 'retain', False)))
        except Exception:
            log.exception('MQTT marker handling failed')

    def handle(self, topic, payload, retained=False, now=None):
        """Record one message if it matches. Returns the stored marker time or None."""
        if retained or self._config is None:
            return None
        if isinstance(payload, str):
            payload = payload.encode('utf-8')
        if len(payload) > MAX_PAYLOAD:
            return None
        rule = None
        for candidate in self._rules:
            if _match(candidate, topic, payload):
                rule = candidate
                break
        if rule is None:
            return None
        timestamp = self._clock() if now is None else float(now)
        with self._lock:
            previous = self._dedupe.get(rule)
            if previous is not None and 0 <= timestamp-previous < DEDUPE_SECONDS:
                return None
            recent = self._recent[rule]
            while recent and timestamp-recent[0] >= RATE_WINDOW:
                recent.popleft()
            if len(recent) >= RATE_LIMIT:
                return None
            day = dt.datetime.fromtimestamp(timestamp, ZoneInfo(SITE_TIMEZONE)).date().isoformat()
            counted_day, count = self._day_counts.get(rule, (None, 0))
            if counted_day != day:
                count = 0
            if count >= DAY_LIMIT:
                return None
            self.index.add_marker(timestamp, rule.label, rule.icon)
            self._dedupe[rule] = timestamp
            recent.append(timestamp)
            self._day_counts[rule] = (day, count+1)
            self._last = timestamp
        return timestamp
