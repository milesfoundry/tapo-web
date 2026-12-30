# tapo-web

Web viewer for a Tapo C120's SD card. It logs in to the camera directly and serves:

- live preview in SD or HD (SD also has a low-latency fragmented MP4 stream),
- a timeline of SD-card recordings and camera events,
- on-demand HLS playback, thumbnails and MP4 downloads.

No NVR is involved.

It has no login of its own. It is designed to run behind an authenticating reverse proxy, reachable only from that proxy, which adds a shared-secret header on every request. The proxy performs authentication and TLS; `tapo-web` checks the connecting address, the `Host` header and the secret header. Do not expose it directly to the internet.

Not affiliated with TP-Link or Frigate.

## Requirements

- A Tapo C120 camera reachable from the host (ports 443 and 8800), with SD-card recordings and events enabled.
- Docker, or Python 3.14 with the dependencies in the `Dockerfile` (`flask`, `gunicorn`, `pytapo`, `paho-mqtt`) plus `ffmpeg`.
- An authenticating reverse proxy in front of the service that sets the origin-secret header and is the only source address allowed to connect.
- For the systemd unit: systemd with encrypted credentials (`systemd-creds`) and the `docker` CLI.
- For `tests/ui.cjs` only: Node.js, Playwright and Chromium.

## Configuration

Environment variables:

| Variable | Meaning |
|---|---|
| `TAPO_HOST` | Camera address. |
| `GATEWAY_IP` | Source address (the reverse proxy) allowed to connect; every other source gets 403. |
| `PUBLIC_HOST` | Exact `Host` header clients must send. |
| `CREDENTIALS_DIRECTORY` | Directory holding credential files `camera` and `origin`, plus the optional `mqtt` file (default `/run/secrets` in the image). |
| `ORIGIN_HEADER` | Request header the proxy sends with the origin secret (default `X-MW-Origin`). |
| `STATE_DIRECTORY` | Persistent state directory for the SQLite index (default `/state`). |
| `CACHE_DIRECTORY` | Directory for cached media segments (default `/cache`; the image uses `/tmp/tapo-web`). |
| `CACHE_MB` | Media cache limit in MB (default `160`). |

Credential files:

- `camera`: the camera account password, with no trailing newline required. The username is `admin`.
- `origin`: the shared secret the reverse proxy must send in the `ORIGIN_HEADER` header.
- `mqtt` (optional): JSON configuration for MQTT event markers. Without this file the feature is off.

`GET /health` responds `ok` from `GATEWAY_IP` without the host or header checks.

## MQTT event markers (optional)

A button or sensor that publishes to an MQTT broker can add markers to the viewer's events list and timeline. The viewer only opens a read-only subscription to the configured topics (QoS 1) and never publishes. It needs no internet access; markers are stored in the local SQLite index and kept for the same 30 days as the camera index.

Create a credential file `mqtt` in `CREDENTIALS_DIRECTORY` with JSON like this generic example:

```json
{"host":"192.0.2.20","port":1883,"username":"tapo-web","password":"broker-password",
 "markers":[{"topic":"zigbee2mqtt/doorbell","field":"action",
             "values":["single","double","long"],"label":"Doorbell","icon":"bell"}]}
```

- `markers` is a non-empty list. Each entry needs `topic`, `label` and optional `icon` (`bell`, `door`, `sensor` or `marker`).
- `field` and `values` are optional. Without them any message on the topic marks. With `field`, the payload must be a JSON object whose field value matches one of `values` (strings or numbers).
- Messages larger than 4 KB, retained messages, unparsable payloads (when `field` is set) and repeats of the same marker within 3 seconds are ignored. Each marker is limited to 10 stored events per minute and 1000 per day.
- Markers for the selected day appear as cyan cards in the events list (with the configured label and icon) and as cyan diamond markers on the timeline. Selecting one plays from 10 seconds before the press, or shows the usual gap message when there is no recording. Markers respect the existing event type filter.
- `GET /status` includes `mqtt` with `state` (`disabled`, `disconnected` or `connected`) and `last` (the UTC time of the last stored marker, or `null`); it never includes the host or credentials.
- If the credential file is malformed the error is logged without the password, the marker feature stays off and the viewer still starts.

MQTT client and broker failures do not delay the viewer; the subscriber retries in the background with bounded back-off and resubscribes on reconnect.

### Read-only broker ACL

Give the viewer its own broker user that can only read the configured topics. A minimal Mosquitto example:

```
# mosquitto.conf
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/acl
```

```
# /etc/mosquitto/acl
user tapo-web
topic read zigbee2mqtt/doorbell

user zigbee2mqtt
topic write zigbee2mqtt/doorbell
```

### systemd drop-in

Install the example drop-in to enable the credential without changing the base unit:

```
install -d -m 0755 /etc/systemd/system/tapo-web@.service.d
install -m 0644 tapo-web-mqtt.conf.example /etc/systemd/system/tapo-web@.service.d/mqtt.conf
```

It adds `LoadCredentialEncrypted=mqtt:/etc/credstore.encrypted/tapo-web-mqtt` and an `ExecStartPre` that copies the decrypted credential into `/run/tapo-web-%i/secrets/mqtt` owned by `10001:10001` with mode `0400`. Create the encrypted credential with:

```
systemd-creds encrypt --name=mqtt - /etc/credstore.encrypted/tapo-web-mqtt < mqtt.json
```

The systemd template also reads `/etc/tapo-web.env`, which supplies `GATEWAY_IP`, `PUBLIC_HOST`, `TAPO_HOST`, `BIND_IP` and a digest-pinned `IMAGE` reference. See `tapo-web.env.example`.

## Install with systemd and Docker

1. Build and push an image, or use a published digest from `ghcr.io/milesfoundry/tapo-web`.
2. Create `/etc/tapo-web.env` from `tapo-web.env.example` with real values (`chmod 600`).
3. Create the encrypted credentials:

   ```
   printf '%s' 'camera-password' | systemd-creds encrypt --name=camera - /etc/credstore.encrypted/tapo-web-camera
   printf '%s' 'proxy-shared-secret' | systemd-creds encrypt --name=origin - /etc/credstore.encrypted/tapo-web-origin
   ```

4. Install the unit and start it with the port to listen on:

   ```
   install -m 0644 tapo-web@.service /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now tapo-web@8777.service
   ```

The container listens on `BIND_IP:<port>`. Configure the reverse proxy to forward to that address, send the `Host` matching `PUBLIC_HOST`, and set the `ORIGIN_HEADER` header to the origin secret.

To run the container directly instead:

```
docker run --name tapo-web --read-only --tmpfs /tmp \
  -v /path/to/secrets:/run/secrets:ro -v /path/to/state:/state \
  -e GATEWAY_IP=203.0.113.20 -e PUBLIC_HOST=tapo.example.com -e TAPO_HOST=192.0.2.10 \
  ghcr.io/milesfoundry/tapo-web@sha256:<digest>
```

The container runs as UID/GID 10001 and listens on port 8777 by default.

## Storage and memory

Video is cached only in the cache directory (`/tmp/tapo-web` in the container) and live preview files in `/tmp/tapo-live`; with the systemd unit both are in RAM-backed tmpfs. The cache is emptied at start, capped at `CACHE_MB`, swept every minute for expired files and abandoned work, and the least recently used files are removed first. MP4 downloads are streamed and never stored. The only persistent file is the index in `/state`, kept for 30 days (recording spans, camera events and optional MQTT markers). Recording spans always match what is still on the card; when the card overwrites old clips, their events stay in the list for the same 30 days and are marked unavailable. `GET /status` reports cache size, evictions, memory, camera state, recent download throughput and MQTT marker state.

## Tests

No camera is needed; `tests/fake.py` stands in for it.

```
docker build -t tapo-web:dev .
docker run --rm --network none --read-only --tmpfs /tmp \
  -v "$PWD/tests:/tests:ro" -e PYTHONPATH=/tests:/app -w /tests \
  tapo-web:dev python3 /tests/test_all.py
```

Local UI check (needs the fake camera server on `127.0.0.1:8796` and Playwright/Chromium available):

```
PUBLIC_HOST=127.0.0.1:8796 GATEWAY_IP=127.0.0.1 \
  PYTHONPATH=.:tests python3 -m gunicorn --bind 127.0.0.1:8796 --workers 1 'fake:app()'
NODE_PATH=/path/to/node_modules node tests/ui.cjs
```

`tests/ui.cjs` accepts `BASE_URL`, `CHROME`, and `SHOTS_DIR`.

An optional end-to-end MQTT test runs against a local `eclipse-mosquitto:2` Docker container when Docker is available (it is skipped otherwise and is not part of the network-isolated CI image run):

```
docker pull eclipse-mosquitto:2
python3 tests/test_mqtt_e2e.py
```

## Limits

- Only tested with a Tapo C120. Other Tapo models may use different APIs or event codes.
- Uses the unofficial [`pytapo`](https://github.com/JurajNyiri/pytapo) library, so a firmware change can break camera access.
- Dates and times in the UI use `Europe/London`.
- Single camera, single user view. The camera serves one download at a time; playback takes priority over downloads and thumbnails.

## Files

- `service.py`: long-lived camera login, request prioritisation, backoff on failed logins, download limits and `/status` metrics.
- `media.py`: segments recordings into 10-second HLS pieces on demand and builds MP4 exports and thumbnails.
- `cache.py`: cache accounting and garbage collection.
- `live.py`: shared live previews per quality, one `ffmpeg` per active quality; SD also emits a fragmented MP4 low-latency stream.
- `viewer.py`: Flask routes, origin/Host/source guard, live endpoints and SQLite recording/event/marker index.
- `markers.py`: optional MQTT subscription, filtering, de-duplication, rate limiting and marker status.
- `camera.py`: standalone read-only CLI and parsing helpers.
- `index.html`, `style.css`, `viewer.js`, `player.js`, `timeline.js`: web UI and playback.
- `tests/fake.py`, `tests/test_all.py`, `tests/ui.cjs`, `tests/test_mqtt_e2e.py`: fake camera, Python tests, Playwright UI check and optional Mosquitto test.
- `tapo-web@.service`, `tapo-web.env.example`, `tapo-web-mqtt.conf.example`: systemd template unit, placeholder environment file and optional MQTT credential drop-in example.

`hls.light.min.js` is hls.js 1.6.15 (Apache-2.0, see `hls.LICENSE`).
