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
- Docker, or Python 3.14 with the dependencies in the `Dockerfile` (`flask`, `gunicorn`, `pytapo`) plus `ffmpeg`.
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
| `CREDENTIALS_DIRECTORY` | Directory holding credential files `camera` and `origin` (default `/run/secrets` in the image). |
| `ORIGIN_HEADER` | Request header the proxy sends with the origin secret (default `X-MW-Origin`). |
| `STATE_DIRECTORY` | Persistent state directory for the SQLite index (default `/state`). |
| `CACHE_DIRECTORY` | Directory for cached media segments (default `/cache`; the image uses `/tmp/tapo-web`). |
| `CACHE_MB` | Media cache limit in MB (default `160`). |

Credential files:

- `camera`: the camera account password, with no trailing newline required. The username is `admin`.
- `origin`: the shared secret the reverse proxy must send in the `ORIGIN_HEADER` header.

`GET /health` responds `ok` from `GATEWAY_IP` without the host or header checks.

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

Video is cached only in the cache directory (`/tmp/tapo-web` in the container) and live preview files in `/tmp/tapo-live`; with the systemd unit both are in RAM-backed tmpfs. The cache is emptied at start, capped at `CACHE_MB`, swept every minute for expired files and abandoned work, and the least recently used files are removed first. MP4 downloads are streamed and never stored. The only persistent file is the index in `/state`, kept for 30 days. `GET /status` reports cache size, evictions, memory, camera state and recent download throughput.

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
- `viewer.py`: Flask routes, origin/Host/source guard, live endpoints and SQLite recording/event index.
- `camera.py`: standalone read-only CLI and parsing helpers.
- `index.html`, `style.css`, `viewer.js`, `player.js`, `timeline.js`: web UI and playback.
- `tests/fake.py`, `tests/test_all.py`, `tests/ui.cjs`: fake camera, Python tests and Playwright UI check.
- `tapo-web@.service`, `tapo-web.env.example`: systemd template unit and placeholder environment file.

`hls.light.min.js` is hls.js 1.6.15 (Apache-2.0, see `hls.LICENSE`).
