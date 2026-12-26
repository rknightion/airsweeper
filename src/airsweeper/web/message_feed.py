"""Publish a private Messages companion to the browser's call snapshot."""

import argparse
import json
import math
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from airsweeper import listen_sondes, listen_store

PICTURES = {
    "lrpt": ("meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"),
    "hrpt": ("meteor_hrpt", "metop_ahrpt", "fengyun3_ab_ahrpt", "fengyun3_c_ahrpt"),
}
SIGNALLING = {
    "orbcomm": {"sync": ("channel_hz",), "channel list": ("list_index",)},
    "inmarsat-c": {"bulletin": ("network_version", "frame", "signalling_channels", "services")},
}
CHECKS = {
    **dict.fromkeys(SIGNALLING, "Fletcher-16"),
    "rs41": "block CRC",
    "dfm": "Hamming",
    "m10": "Meteomodem checksum",
    "m20": "Meteomodem checksum",
    "sat-telemetry": "GEOSCAN CRC16",
    **dict.fromkeys(PICTURES, "CCSDS Reed-Solomon (255,223)"),
}
PNG = re.compile(r"[a-f0-9]{64}\.png")
_APP_ID = int.from_bytes(b"ASMR", "big")
_SCHEMA = f"""
PRAGMA application_id={_APP_ID};
PRAGMA user_version=1;
CREATE TABLE feed(refreshed TEXT);
INSERT INTO feed VALUES(CURRENT_TIMESTAMP);
CREATE TABLE reports(at_utc TEXT,hz INTEGER,mode TEXT,check_kind TEXT,readings TEXT,picture TEXT) STRICT;
CREATE INDEX newest ON reports(at_utc);
CREATE INDEX gallery ON reports(at_utc) WHERE picture IS NOT NULL;
CREATE INDEX media ON reports(picture) WHERE picture IS NOT NULL;
"""
# Only the envelope written by harvest.events. Unknown protocol selectors and
# protection flags are not an invitation to interpret a different kind of data.
_ENVELOPE = {
    "recording",
    "utc",
    "frequency_hz",
    "mode",
    "decoder",
    "decoder_version",
    "passed",
    "check",
    "decoded",
    "sample_offset",
    "window_first",
    "window_samples",
    "window_width_hz",
    "length_samples",
    "width_hz",
    "level_db",
    "snr_db",
    "measurement_window_s",
    "duration_s",
    "timing",
    "time_basis",
    "event_index",
    "measurements",
    "parties",
    "format",
    "latitude",
    "longitude",
}
_SONDE_TYPES = {
    "rs41": {"RS41", "RS41-SG", "RS41-SGP"},
    "dfm": {"DFM", "DFM06", "DFM09", "DFM17"},
    "m10": {"M10"},
    "m20": {"M20"},
}
_WINDOW = {"type", "timing", "time_window_s", "predicted_norad"}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous fields")
    return obj


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _readings(mode, data, variant, position):
    if mode in PICTURES:
        if variant not in PICTURES[mode] or set(data) - _WINDOW - {
            "variant",
            "image",
            "width",
            "height",
            "frames_in_run",
        }:
            return None
        if not PNG.fullmatch(data["image"]):
            return None
        fields = {key: data[key] for key in ("width", "height", "frames_in_run")}
        if all(type(n) is int and n > 0 for n in fields.values()) and fields["frames_in_run"] >= 3:
            return fields
        return None
    if mode in SIGNALLING:
        names = SIGNALLING[mode][variant]
        if (
            set(data)
            - _WINDOW
            - set(names)
            - {"variant", "frame_hex", "channels", "station", "satellite"}
        ):
            return None
        return {key: data[key] for key in names}
    if variant is not None:
        return None
    if mode == "sat-telemetry":
        if set(data) - _WINDOW - {"octets", "frame_hex", "norad"}:
            return None
        n = data["octets"]
        return {"octets": n} if type(n) is int and n > 0 else None
    if (
        set(data)
        - _WINDOW
        - {"parties", "measurements", "telemetry", "latitude", "longitude", "position_format"}
    ):
        return None
    raw = data.get("telemetry", {})
    if not isinstance(raw, dict):
        return None
    if raw:
        # Do not copy optional calibration, auxiliary payloads or identifiers.
        if not isinstance(raw["type"], str) or raw["type"].upper() not in _SONDE_TYPES[mode]:
            return None
        if any(
            key.casefold()
            in {
                "protected",
                "protocol",
                "mode",
                "format",
                "decoder",
                "system",
                "encrypted",
                "variant",
                "check",
                "passed",
                "frame_type",
                "position_format",
            }
            for key in raw
        ):
            return None
    fields = {}
    if position:
        lat, lon, altitude, speed, course, fmt = position
        if (
            fmt != mode
            or data["position_format"] != mode
            or data["latitude"] != lat
            or data["longitude"] != lon
            or raw.get("lat", lat) != lat
            or raw.get("lon", lon) != lon
            or not -90 <= lat <= 90
            or not -180 <= lon <= 180
        ):
            return None
        fields.update(latitude=lat, longitude=lon)
        for key, value in (("altitude m", altitude), ("speed", speed), ("course", course)):
            if value is not None:
                fields[key] = value
    if "frame" in raw:
        fields["frame"] = raw["frame"]
    for key, unit in listen_sondes.UNITS.items():
        if key in raw:
            fields[f"{key} {unit}"] = raw[key]
    return fields


def _report(row):
    utc, hz, mode, variant, frame, check, decoder, version, body, *fix = row
    if (
        mode not in CHECKS
        or check != CHECKS[mode]
        or decoder != "packet-" + mode
        or not re.fullmatch("[a-f0-9]{64}", version)
        or type(hz) is not int
        or not 0 < hz <= 10**13
    ):
        return None
    obj = json.loads(body, object_pairs_hook=_unique)
    if not isinstance(obj, dict) or set(obj) - _ENVELOPE:
        return None
    data = obj["decoded"]
    if (
        not isinstance(data, dict)
        or obj["passed"] is not True
        or obj["check"] != check
        or obj["mode"] != mode
        or obj["decoder"] != decoder
        or obj["decoder_version"] != version
        or obj["frequency_hz"] != hz
        or listen_store._stamp(obj["utc"]) != utc
        or data["type"] != frame
        or frame != ("geoscan" if mode == "sat-telemetry" else mode)
        or data.get("variant") != variant
    ):
        return None
    if fix[-1] is not None:
        if (
            mode not in listen_sondes.MODES
            or obj["format"] != mode
            or [obj["latitude"], obj["longitude"]] != fix[:2]
        ):
            return None
    elif {"format", "latitude", "longitude"} & obj.keys() or "position_format" in data:
        return None
    fields = _readings(mode, data, variant, fix if fix[-1] is not None else None)
    if fields and all(_number(v) for v in fields.values()):
        return utc, hz, mode, check, json.dumps(fields), data.get("image")
    return None


def _copy(src, db, readers):
    rows = src.execute("""SELECT m.utc,m.frequency_hz,m.protocol,m.variant,m.frame_type,m.check_kind,
        m.decoder,m.version,m.fields,p.latitude,p.longitude,p.altitude,p.speed,p.course,p.format
        FROM messages m JOIN runs r ON r.id=m.run LEFT JOIN positions p ON p.message=m.id
        WHERE r.program='harvest' AND r.result='ok' AND m.passed=1 AND m.encrypted=0
        AND m.text IS NULL AND length(CAST(m.fields AS BLOB))<=65536""")
    for row in rows:
        if row[6] not in readers:
            continue
        try:
            report = _report(row)
        except KeyError, TypeError, ValueError, OverflowError, RecursionError:
            continue
        if report:
            db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?)", report)


def private(info):
    return info.st_uid == os.getuid() and not info.st_mode & 0o077


@contextmanager
def snapshot(path):
    """Accept only closed browser files, including older calls-only feeds."""
    if (
        not path.is_file()
        or path.resolve() != path.absolute()
        or any(
            path.with_name(path.name + suffix).exists() for suffix in ("-journal", "-wal", "-shm")
        )
    ):
        raise ValueError("expected a private snapshot")
    with closing(listen_store._open(path, read_only=True, allow_feed=True, immutable=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "feed" not in tables or "runs" in tables:
            raise ValueError("not a browser snapshot")
        if "reports" in tables and db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:
            raise ValueError("not a Messages snapshot")
        yield db if "reports" in tables else None


@contextmanager
def _stage(output):
    if (
        output.resolve() != output.absolute()
        or not private(output.parent.stat())
        or output.is_symlink()
    ):
        raise ValueError("choose a private output folder")
    if output.exists():
        with snapshot(output) as previous:
            if previous is None:
                raise ValueError("choose a separate Messages output")
    with TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory) / "next.db"
        stage.touch(mode=0o600)
        with closing(sqlite3.connect(stage)) as db:
            db.executescript(_SCHEMA)
            yield db
            db.commit()
        os.replace(stage, output)


def local(source, output):
    """Rebuild from a completed, private harvest, never the calls feed."""
    if source.resolve() == output.resolve() or not source.is_file():
        raise ValueError("choose separate input and output files")
    wal = source.with_name(source.name + "-wal")
    if source.with_name(source.name + "-journal").exists() or (wal.exists() and wal.stat().st_size):
        raise ValueError("publish from a closed, checkpointed harvest")
    with (
        _stage(output) as db,
        closing(listen_store._open(source, read_only=True, immutable=True)) as src,
    ):
        src.execute("PRAGMA trusted_schema=OFF")
        if src.execute("SELECT 1 FROM runs WHERE result='running' LIMIT 1").fetchone():
            raise ValueError("publish after the harvest finishes")
        _copy(src, db, {"packet-" + mode for mode in CHECKS})


def _jobs(index):
    from airsweeper import listen_shared

    if index.suffix == ".json":
        for job in json.loads(index.read_bytes(), object_pairs_hook=_unique)["recordings"]:
            yield job["ordinal"], job["layers"]
    else:
        for ordinal, (plan, attempt, rid, digest) in listen_shared._jobs(index).items():
            yield (
                ordinal,
                [
                    {
                        "plan": plan,
                        "artifact": attempt or None,
                        "legacy": rid or None,
                        "digest": digest,
                        "readers": ["packet-" + mode for mode in CHECKS],
                    }
                ],
            )


def shared(index, output, root, legacy):
    """Use only the accepted CSV attempts or selected release-index readers."""
    from airsweeper.harvest import bundles, overlay

    root = root.resolve(strict=True)
    legacy = legacy.resolve(strict=True)
    if (
        not legacy.is_relative_to(root)
        or output.resolve().is_relative_to(root)
        or output.resolve() == index.resolve()
    ):
        raise ValueError("keep the feed outside the results")
    seen = set()
    snapshots = {}
    with _stage(output) as db:
        for ordinal, layers in _jobs(index):
            if ordinal in seen:
                raise ValueError("duplicate recording")
            seen.add(ordinal)
            with (
                overlay.sources(
                    root, ordinal, layers, legacy / "harvest.db", snapshots=snapshots
                ) as sources,
                bundles.immutable(sources[0][0]) as src,
            ):
                overlay.project(src, sources)
                # project filters readers only for multi-layer jobs.
                _copy(src, db, {name for _, _, names, _ in sources for name in names})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    for action, names in ((local, "source output"), (shared, "index output root legacy")):
        command = commands.add_parser(action.__name__)
        command.set_defaults(action=action)
        for name in names.split():
            command.add_argument(name, type=Path)
    args = vars(parser.parse_args())
    args.pop("action")(**args)
