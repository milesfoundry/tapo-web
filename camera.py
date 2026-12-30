#!/usr/bin/env python3

# /// script
# dependencies = ["pytapo>=3.4.18,<4"]
# ///

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time as time_module
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from pytapo import Tapo

DEFAULT_HOST = "127.0.0.1"
DEFAULT_USER = "admin"
DEFAULT_CONTROL_PORT = 443
DEFAULT_STREAM_PORT = 8800
DEFAULT_PASSWORD_OP_REF = ""
DEFAULT_SSH_KEY = ""
SITE_TIMEZONE = "Europe/London"
CALL_SPACING_SECONDS = 1.5
CONNECT_TIMEOUT = 8

# alarm_type / vedio_type codes reported by Tapo playback and detection APIs.
# The C120 reports 1 (scheduled/continuous) and 6 (person); others follow the
# community mapping documented for other Tapo models.
TYPE_NAMES = {
    1: "continuous",
    2: "motion",
    4: "line_crossing",
    6: "person",
    8: "vehicle",
    9: "pet",
    20: "face",
}

# events_1 bitmask: bit 1 (2) motion, bit 3 (8) line crossing, bit 5 (32)
# person, bit 7 (128) vehicle, bit 8 (256) pet, bit 19 (524288) AI person/face.
EVENT_BITS = {
    2: "motion",
    8: "line_crossing",
    32: "person",
    128: "vehicle",
    256: "pet",
    524288: "person_ai",
}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def camera_endpoint(
    camera_host: str,
    via_ssh: str | None,
    ssh_user: str,
    ssh_key: str,
    control_port: int,
    stream_port: int,
) -> Iterator[tuple[str, int, int]]:
    """Yield (host, control_port, stream_port) for direct or SSH-tunnelled use."""
    if not via_ssh:
        yield camera_host, control_port, stream_port
        return

    local_control = free_port()
    local_stream = free_port()
    command = [
        "ssh",
        "-i",
        ssh_key,
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT}",
        "-o",
        "ExitOnForwardFailure=yes",
        "-N",
        "-L",
        f"127.0.0.1:{local_control}:{camera_host}:{control_port}",
        "-L",
        f"127.0.0.1:{local_stream}:{camera_host}:{stream_port}",
        f"{ssh_user}@{via_ssh}",
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time_module.monotonic() + CONNECT_TIMEOUT
        while time_module.monotonic() < deadline:
            if process.poll() is not None:
                detail = (process.stderr.read() if process.stderr else "").strip()
                raise RuntimeError(f"SSH tunnel failed: {detail or 'process exited'}")
            try:
                with socket.create_connection(("127.0.0.1", local_control), timeout=0.25):
                    break
            except OSError:
                time_module.sleep(0.1)
        else:
            raise RuntimeError("SSH tunnel timed out")
        yield "127.0.0.1", local_control, local_stream
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)


def read_password(password_ref: str | None) -> str:
    """Read the cloud password from the environment or 1Password."""
    for variable in ("TAPO_CLOUD_PASSWORD", "TP_LINK_PASSWORD"):
        value = os.environ.get(variable)
        if value:
            return value

    if not password_ref:
        raise RuntimeError(
            "Set TAPO_CLOUD_PASSWORD or TP_LINK_PASSWORD, or provide --password-op-ref."
        )

    try:
        result = subprocess.run(
            ["op", "read", password_ref],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Neither a password environment variable nor op was available") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"1Password read failed for {password_ref}: {exc.stderr.strip()}") from exc

    password = result.stdout.strip()
    if not password:
        raise RuntimeError("1Password returned an empty password")
    return password


def sanitise(value: Any, password: str) -> Any:
    """Remove the cloud password from exception text or structured output."""
    if isinstance(value, str):
        return value.replace(password, "[REDACTED]") if password else value
    if isinstance(value, dict):
        return {str(key): sanitise(item, password) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitise(item, password) for item in value]
    return value


def type_name(code: Any) -> str:
    try:
        number = int(code)
    except (TypeError, ValueError):
        return "unknown"
    return TYPE_NAMES.get(number, f"type_{number}")


def format_timestamp(timestamp: int | float, timezone_name: str = SITE_TIMEZONE) -> str:
    moment = datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone(
        ZoneInfo(timezone_name)
    )
    return moment.strftime("%Y-%m-%d %H:%M:%S %Z")


def flatten_days(results: Any) -> list[str]:
    """Normalise searchDateWithVideo results into sorted YYYYMMDD strings."""
    days: list[str] = []
    for row in results or []:
        for value in row.values() if isinstance(row, dict) else []:
            if isinstance(value, dict) and value.get("date"):
                days.append(str(value["date"]))
    return sorted(set(days))


def flatten_recordings(results: Any) -> list[dict[str, Any]]:
    """Normalise getRecordings results into start/end/type dictionaries."""
    clips: list[dict[str, Any]] = []
    for row in results or []:
        for index, value in row.items() if isinstance(row, dict) else []:
            if not (isinstance(value, dict) and "startTime" in value):
                continue
            raw_type = value.get("vedio_type", value.get("video_type"))
            clip = {
                "index": index,
                "start": int(value["startTime"]),
                "end": int(value["endTime"]),
                "type_code": int(raw_type) if str(raw_type).lstrip("-").isdigit() else None,
                "type": type_name(raw_type),
            }
            clips.append(clip)
    return sorted(clips, key=lambda clip: clip["start"])


def decode_event(
    event: dict[str, Any], time_correction: int = 0
) -> dict[str, Any]:
    """Decode one getEvents row.

    ``start``/``end`` stay in the camera clock (what recordings/thumb/download
    take); ``start_local``/``end_local`` apply the camera time correction for
    display.
    """
    raw_bits = event.get("events_1")
    try:
        bits = int(raw_bits) if raw_bits is not None else 0
    except (TypeError, ValueError):
        bits = 0
    flags = [name for value, name in EVENT_BITS.items() if bits & value]
    alarm_code = event.get("alarm_type")
    try:
        alarm_number = int(alarm_code) if alarm_code is not None else None
    except (TypeError, ValueError):
        alarm_number = None
    start = int(event["start_time"])
    end = int(event["end_time"])
    decoded = {
        "start": start,
        "end": end,
        "start_local": format_timestamp(start + time_correction),
        "end_local": format_timestamp(end + time_correction),
        "alarm_type": alarm_number if alarm_number is not None else alarm_code,
        "event": type_name(alarm_number) if alarm_number is not None else "unknown",
        "events_1": bits if raw_bits is not None else None,
        "flags": flags,
    }
    if event.get("event_info"):
        decoded["event_info"] = event["event_info"]
    return decoded


def parse_moment(value: str, timezone_name: str = SITE_TIMEZONE) -> int:
    """Parse an epoch or local ISO-ish timestamp into epoch seconds."""
    text = value.strip()
    if text.lstrip("-").isdigit():
        return int(text)
    zone = ZoneInfo(timezone_name)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"Invalid time {value!r}; use epoch seconds or ISO like 2026-12-27T09:40:00"
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return int(moment.timestamp())


def day_bounds(day_text: str, timezone_name: str = SITE_TIMEZONE) -> tuple[int, int]:
    """Return [start, end) epoch seconds for a local YYYYMMDD date."""
    day = datetime.strptime(day_text, "%Y%m%d").date()
    zone = ZoneInfo(timezone_name)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return int(start.timestamp()), int(end.timestamp())


def event_matches(event: dict[str, Any], wanted: set[str] | None) -> bool:
    if not wanted:
        return True
    labels = {str(event.get("event", "")).lower(), *(flag.lower() for flag in event.get("flags", []))}
    return bool(labels & wanted)


def pause() -> None:
    """Keep control calls spaced to avoid the camera's repeat-request error."""
    time_module.sleep(CALL_SPACING_SECONDS)


@contextmanager
def open_tapo(
    args: argparse.Namespace,
    password: str,
) -> Iterator[Tapo]:
    """Open an SSH tunnel if requested and return an authenticated client."""
    from pytapo import Tapo

    with camera_endpoint(
        args.host,
        args.via_ssh,
        args.ssh_user,
        args.ssh_key,
        args.control_port,
        args.stream_port,
    ) as (host, control_port, stream_port):
        tapo = Tapo(
            host,
            args.user,
            password,
            password,
            controlPort=control_port,
            streamPort=stream_port,
            printDebugInformation=False,
            printWarnInformation=False,
            redactConfidentialInformation=True,
        )
        try:
            yield tapo
        finally:
            try:
                tapo.close()
            except Exception:
                pass


def emit_json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=str))


def command_info(tapo: Tapo, args: argparse.Namespace) -> int:
    basic = tapo.basicInfo
    flat = basic.get("device_info", {}).get("basic_info", basic)
    info: dict[str, Any] = {
        "model": flat.get("device_model"),
        "hardware": flat.get("hw_version"),
        "firmware": flat.get("sw_version"),
        "timezone": tapo.getTimezone(),
        "time_correction": tapo.getTimeCorrection(),
    }
    pause()
    sd = tapo.getSDCard()
    cards: list[dict[str, Any]] = []
    for row in sd or []:
        if not isinstance(row, dict):
            continue
        for value in row.values():
            if isinstance(value, dict) and "status" in value:
                cards.append(
                    {
                        "status": value.get("status"),
                        "detect_status": value.get("detect_status"),
                        "rw_attr": value.get("rw_attr"),
                        "loop_record_status": value.get("loop_record_status"),
                        "video_total_space": value.get("video_total_space"),
                        "video_free_space": value.get("video_free_space"),
                    }
                )
    info["sd_cards"] = cards
    if args.json:
        emit_json(info)
    else:
        print(f"Model: {info['model']} (hw {info['hardware']}, firmware {info['firmware']})")
        print(f"Time correction: {info['time_correction']}s")
        for card in cards:
            print(
                "SD card: "
                f"{card['status']}/{card['detect_status']}, {card['rw_attr']}, "
                f"loop={card['loop_record_status']}, "
                f"free {card['video_free_space']} of {card['video_total_space']}"
            )
    return 0


def command_days(tapo: Tapo, args: argparse.Namespace) -> int:
    end = args.until or datetime.now(tz=ZoneInfo(SITE_TIMEZONE)).strftime("%Y%m%d")
    start = args.since or (
        datetime.now(tz=ZoneInfo(SITE_TIMEZONE)) - timedelta(days=60)
    ).strftime("%Y%m%d")
    days = flatten_days(tapo.getRecordingsList(start, end))
    if args.json:
        emit_json(days)
    else:
        for day in days:
            print(day)
    return 0


def command_recordings(tapo: Tapo, args: argparse.Namespace) -> int:
    clips = flatten_recordings(tapo.getRecordings(args.date))
    if args.json:
        emit_json(clips)
    else:
        for clip in clips:
            print(
                f"{clip['start']} {clip['end']} "
                f"{format_timestamp(clip['start'])} -> {format_timestamp(clip['end'])} "
                f"{clip['type']}"
            )
    return 0


def command_events(tapo: Tapo, args: argparse.Namespace) -> int:
    if args.date:
        start, end = day_bounds(args.date)
    else:
        end = parse_moment(args.until) if args.until else int(time_module.time()) + 60
        start = parse_moment(args.since) if args.since else end - 24 * 3600
    if end <= start:
        raise ValueError("--until/--to must be later than --since/--from")

    wanted = None
    if args.type:
        wanted = {item.strip().lower() for item in args.type.split(",") if item.strip()}
        valid = set(TYPE_NAMES.values()) | set(EVENT_BITS.values())
        unknown = wanted - valid
        if unknown:
            raise ValueError(
                f"Unknown event type(s): {', '.join(sorted(unknown))}; "
                f"choose from {', '.join(sorted(valid))}"
            )

    raw_events = tapo.getEvents(start, end)
    # pytapo's getEvents adds the camera time correction to start_time/end_time.
    # Subtract it so start/end remain the camera-clock values that recordings,
    # thumbnails and downloads use, and apply it again for display only.
    correction = int(tapo.getTimeCorrection() or 0)
    events = []
    for event in raw_events or []:
        camera_event = dict(event)
        camera_event["start_time"] = int(event["start_time"]) - correction
        camera_event["end_time"] = int(event["end_time"]) - correction
        events.append(decode_event(camera_event, correction))
    events = [event for event in events if event_matches(event, wanted)]
    events.sort(key=lambda event: event["start"])
    if args.limit:
        events = events[-args.limit :]
    if args.json:
        emit_json(events)
    else:
        for event in events:
            flags = ",".join(event["flags"]) or "-"
            print(
                f"{event['start']} {event['end']} "
                f"{event['start_local']} -> {event['end_local']} "
                f"{event['event']} [{flags}]"
            )
    return 0


def command_thumb(tapo: Tapo, args: argparse.Namespace) -> int:
    from pytapo.media_stream.snapshot import getRecordingSnapshot

    start = parse_moment(args.start)
    image = asyncio.run(getRecordingSnapshot(tapo, start))
    if image is None:
        raise RuntimeError(
            "Camera returned no thumbnail; it only keeps them for detection recordings"
        )
    output = Path(args.out or f"thumb-{start}.jpg")
    output.write_bytes(image)
    result = {"path": str(output), "bytes": len(image), "start": start}
    if args.json:
        emit_json(result)
    else:
        print(f"Wrote {output} ({len(image)} bytes)")
    return 0


def command_snapshot(tapo: Tapo, args: argparse.Namespace) -> int:
    from pytapo.media_stream.snapshot import getSnapshot

    image = asyncio.run(getSnapshot(tapo))
    if image is None:
        raise RuntimeError("Camera returned no snapshot")
    output = Path(args.out or "snapshot.jpg")
    output.write_bytes(image)
    result = {"path": str(output), "bytes": len(image)}
    if args.json:
        emit_json(result)
    else:
        print(f"Wrote {output} ({len(image)} bytes)")
    return 0


def command_download(tapo: Tapo, args: argparse.Namespace) -> int:
    start = parse_moment(args.start)
    end = parse_moment(args.end)
    if end <= start:
        raise ValueError("END must be later than START")
    if not args.out:
        raise ValueError("--out is required for download")
    output = Path(args.out)
    if output.exists() and not args.overwrite:
        raise ValueError(f"{output} exists; pass --overwrite to replace it")
    if output.exists():
        output.unlink()
    if output.parent and not output.parent.exists():
        output.parent.mkdir(parents=True, exist_ok=True)

    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        raise RuntimeError(
            f"Missing required executable(s): {', '.join(missing)}; "
            "pytapo's Downloader needs both ffmpeg and ffprobe on PATH"
        )

    from pytapo.media_stream.downloader import Downloader

    # Downloader expects cached sync values before entering its event loop.
    time_correction = tapo.getTimeCorrection()
    tapo.getUserID()
    directory = str(output.parent.resolve()) + os.sep
    downloader = Downloader(
        tapo,
        start,
        end,
        time_correction,
        directory,
        fileName=output.name,
        overwriteFiles=True,
        output=args.format,
        method=args.method,
    )

    async def run() -> dict[str, Any]:
        last: dict[str, Any] = {}
        async for status in downloader.download():
            last = status
            if not args.quiet and sys.stderr.isatty():
                progress = status.get("progress") or 0
                total = status.get("total") or 0
                print(
                    f"\r{status.get('currentAction', '')} {progress}/{total}",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
        if not args.quiet and sys.stderr.isatty():
            print(file=sys.stderr)
        return last

    last = asyncio.run(run())
    if not output.exists():
        raise RuntimeError(
            f"Download did not produce {output} (last status: {last.get('currentAction')})"
        )
    result = {
        "path": str(output),
        "bytes": output.stat().st_size,
        "start": start,
        "end": end,
        "format": args.format,
    }
    if args.json:
        emit_json(result)
    else:
        print(f"Wrote {output} ({result['bytes']} bytes)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--host", default=os.environ.get("TAPO_HOST", DEFAULT_HOST))
    parser.add_argument("--user", default=os.environ.get("TAPO_USER", DEFAULT_USER))
    parser.add_argument(
        "--password-op-ref",
        default=os.environ.get("TAPO_CLOUD_PASSWORD_OP_REF", DEFAULT_PASSWORD_OP_REF),
        help="1Password reference used when TAPO_CLOUD_PASSWORD/TP_LINK_PASSWORD is unset",
    )
    parser.add_argument(
        "--via-ssh",
        metavar="HOST",
        help="SSH host with a route to the camera, e.g. gateway",
    )
    parser.add_argument("--ssh-user", default="root")
    parser.add_argument("--ssh-key", default=DEFAULT_SSH_KEY)
    parser.add_argument("--control-port", type=int, default=DEFAULT_CONTROL_PORT)
    parser.add_argument("--stream-port", type=int, default=DEFAULT_STREAM_PORT)
    subparsers = parser.add_subparsers(dest="command", required=True)

    info = subparsers.add_parser("info", help="camera and SD-card status")
    info.add_argument("--json", action="store_true")
    info.set_defaults(handler=command_info)

    days = subparsers.add_parser("days", help="dates with recordings")
    days.add_argument("--since", help="first YYYYMMDD date (default: 60 days ago)")
    days.add_argument("--until", help="last YYYYMMDD date (default: today)")
    days.add_argument("--json", action="store_true")
    days.set_defaults(handler=command_days)

    recordings = subparsers.add_parser(
        "recordings", help="list clips for a YYYYMMDD date"
    )
    recordings.add_argument("date", help="camera local date, YYYYMMDD")
    recordings.add_argument("--json", action="store_true")
    recordings.set_defaults(handler=command_recordings)

    events = subparsers.add_parser(
        "events", help="list detection events"
    )
    events.add_argument("--date", help="camera local day, YYYYMMDD")
    events.add_argument("--since", "--from", dest="since", help="epoch or ISO start")
    events.add_argument("--until", "--to", dest="until", help="epoch or ISO end")
    events.add_argument(
        "--type",
        help="comma-separated filter: person,motion,vehicle,pet,line_crossing,person_ai",
    )
    events.add_argument("--limit", type=int, help="keep only the latest N events")
    events.add_argument("--json", action="store_true")
    events.set_defaults(handler=command_events)

    thumb = subparsers.add_parser(
        "thumb", help="fetch the stored thumbnail for a recording start"
    )
    thumb.add_argument("start", help="recording start epoch or ISO time")
    thumb.add_argument("--out", help="output JPEG path")
    thumb.add_argument("--json", action="store_true")
    thumb.set_defaults(handler=command_thumb)

    snapshot = subparsers.add_parser(
        "snapshot", help="fetch the camera's current JPEG view"
    )
    snapshot.add_argument("--out", help="output JPEG path")
    snapshot.add_argument("--json", action="store_true")
    snapshot.set_defaults(handler=command_snapshot)

    download = subparsers.add_parser(
        "download", help="download a clip to MP4 or MPEG-TS"
    )
    download.add_argument("start", help="clip start epoch or ISO time")
    download.add_argument("end", help="clip end epoch or ISO time")
    download.add_argument("--out", required=True, help="output file path")
    download.add_argument("--format", choices=("mp4", "ts"), default="mp4")
    download.add_argument("--method", choices=("download", "playback"), default="download")
    download.add_argument("--overwrite", action="store_true")
    download.add_argument("--quiet", action="store_true")
    download.add_argument("--json", action="store_true")
    download.set_defaults(handler=command_download)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    password = ""
    try:
        password = read_password(args.password_op_ref)
        with open_tapo(args, password) as tapo:
            return args.handler(tapo, args)
    except Exception as exc:
        message = sanitise(f"{type(exc).__name__}: {exc}", password)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
