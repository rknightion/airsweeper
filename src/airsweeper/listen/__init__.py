"""Offline, explicit opt-in export. Never invoked by the recorder or analysis worker."""

from __future__ import annotations

import csv
import errno
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import tempfile
import time
import wave
from collections.abc import Generator, Sequence
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from airsweeper import diagnostics, listen_dmr, listen_store, telemetry
from airsweeper.listen import analogue
from airsweeper.listen import frames as speech
from airsweeper.listen.bank import IQ, RATE, extract, stretches
from airsweeper.listen.decoder import FLAGS, Call, Decoder, Dsd, decode, run
from airsweeper.listen.positions import Fix, aprs, embedded
from airsweeper.listen.recordings import Cut, find
from airsweeper.listen.sync import receive, transmissions
from airsweeper.listen_devices import DEVICES
from airsweeper.listen_devices import packets as device_packets
from airsweeper.listen_readers import NARROW_MODES, ReaderError, reader
from airsweeper.storage import Folder

FIELDS = (
    "utc",
    "onset_utc",
    "time_basis",
    "time_window_s",
    "mhz",
    "mode",
    "status",
    "seconds",
    "slot",
    "source",
    "destination",
    "receiver",
    "file",
    "recording",
    "headers",
    "encrypted",
    "frequency_hz",
    "dbfs",
    "code",
    "ctcss_hz",
    "dcs_code",
    "inverted",
    "alternatives",
    "measurements",
    "snr_db",
    "decoder",
    "decoder_version",
    "sample_offset",
    "width_hz",
    "level_db",
)
MODES = {"ysf": "fusion", "p25-1": "p25", "p25-2": "p25p2", "x2-tdma": "x2"}


DATA_MODES = (
    *(m for m in NARROW_MODES if m not in DEVICES),
    "dmr-data",
    *DEVICES,
    "mpt",
    "telemetry-4fsk",
    "dcs",
    "p25-data",
    "smartnet",
    "edacs",
    "dpmr-data",
    "fusion-data",
    "tetra-bsch",
    "dstar-data",
    "m17-data",
    "nxdn-data",
)


def _csv_text(text: str) -> str:
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


@contextmanager
def workspace(out: Path) -> Generator[Path]:
    """Hold an exclusive lock while cleaning our abandoned scratch and publishing files."""
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(out, os.O_RDONLY)
    try:
        if os.fstat(fd).st_mode & 0o077:
            raise ValueError(
                f"output folder must be private, run chmod 700 -- {shlex.quote(str(out))}"
            )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in out.glob(".listen-*"):
            if not path.is_symlink() and (path / ".airsweeper-scratch").is_file():
                shutil.rmtree(path)
        with tempfile.TemporaryDirectory(dir=out, prefix=".listen-") as name:
            work = Path(name)
            (work / ".airsweeper-scratch").touch()
            yield work
    finally:
        os.close(fd)


def _encode(
    folder: Path, call: Call, when: datetime, hz: int, mode: str, codec: str, number: int
) -> str:
    if call.encrypted or call.wav is None:
        return ""
    name = f"{when:%Y%m%dT%H%M%S%f}Z_{hz}_{mode}_s{call.slot or 0}_tg{call.talkgroup or 'unknown'}_src{call.source or 'unknown'}_{number}.{codec}"
    # The frames share the audio verdict, including unknown privacy.
    archive = call.frames
    if codec == "wav":
        # The harvest joins owned PCM before encoding the complete call.
        if archive:
            shutil.copyfile(call.wav, folder / name)
            speech.append_pcm(folder / name, archive)
        else:
            os.link(call.wav, folder / name)
        return name
    options = (
        ["-c:a", "libmp3lame", "-b:a", "32k"]
        if codec == "mp3"
        else ["-c:a", "aac", "-b:a", "32k", "-f", "adts"]
    )
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-threads",
            "1",
            "-i",
            str(call.wav),
            "-map_metadata",
            "-1",
            "-ac",
            "1",
            *options,
            name,
        ],
        folder,
        call.seconds,
    )
    if not (folder / name).stat().st_size:
        raise ValueError("ffmpeg produced an empty audio file")
    if codec == "mp3" and archive:
        speech.attach(folder / name, archive)
    return name


@dataclass
class Batch:
    """One recording interval on one frequency, including silent intervals."""

    calls: list[dict] = field(default_factory=list)
    positions: list[dict] = field(default_factory=list)
    retry: list[int] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    data_saved: bool = False


def _checkpoint(
    cut: Cut, hz: int, mode: str, codec: str, batches: dict[str, Batch], out: Path | None
) -> str:
    """Version the explicit settings. Dataclass additions must not invalidate a run."""
    settings = {
        "version": 1,
        "first": cut.first,
        "stop": cut.stop,
        "hz": hz,
        "mode": mode,
        "codec": codec,
    }
    if out is None:
        info = cut.data.stat()
        settings.update(
            data=str(cut.data),
            start=cut.start.isoformat(),
            rate=cut.rate,
            centre=cut.centre,
            width=cut.width,
            datatype=cut.datatype,
            scale=cut.scale,
            frames=cut.frames,
            receiver=cut.receiver,
            size=info.st_size,
            mtime_ns=info.st_mtime_ns,
        )
    else:
        # The header's logical dataset path survives archival behind a symlink.
        # Group an uncropped final interval with later versions of a growing file.
        info = cut.data.stat()
        stop = None if cut.stop == cut.source_samples else cut.stop
        scope = (str(cut.data.absolute()), cut.first, stop, hz, mode, codec)
        window = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        settings.update(
            recording=listen_store.identity(cut.recording()),
            output=str(out.resolve()),
            start=cut.start.isoformat(),
            rate=cut.rate,
            centre=cut.centre,
            width=cut.width,
            datatype=cut.datatype,
            scale=cut.scale,
            frames=cut.frames,
            receiver=cut.receiver,
            compressed=cut.compressed,
            known_end=cut.known_end,
            size=info.st_size,
            channel_rate=DEVICES[mode][1] if mode in DEVICES else analogue.rate(mode),
        )
        digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
        stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
        return f"window:{window}:{digest}:" + hashlib.sha256(json.dumps(stamp).encode()).hexdigest()
    key = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    if key in batches or not batches:
        return key
    if out is None:
        # Old loose reports keyed the Python spelling of the original eleven
        # fields. Rebuild only those bytes, independently of the current Cut.
        names = [
            "data",
            "start",
            "rate",
            "centre",
            "width",
            "datatype",
            "scale",
            "first",
            "stop",
            "frames",
            "receiver",
        ]
        for fields in (
            names,
            [*names, "source_start", "source_samples", "source_centre", "checksum"],
        ):
            values = ", ".join(f"{name}={getattr(cut, name)!r}" for name in fields)
            old = f"(Cut({values}), {settings['size']}, {settings['mtime_ns']}, {hz!r}, {mode!r}, {codec!r})"
            previous = hashlib.sha256(old.encode()).hexdigest()
            if previous in batches:
                batches[key] = batches.pop(previous)
                break
    return key


def _worker(
    parent: dict | None,
    cut: Cut,
    hz: int,
    path: Path,
    mode: str,
    codec: str,
    decoder: Decoder,
    previous: Batch | None,
    upgrade: bool,
    database: bool,
) -> Batch:
    if not parent:
        return _channel(cut, hz, path, mode, codec, decoder, previous, upgrade, database)
    with diagnostics.operation(None, parent, "worker") as active:
        if not active:
            return _channel(cut, hz, path, mode, codec, decoder, previous, upgrade, database)
        active.job.phase("decode")
        began = time.monotonic()
        with active.job.reader(mode):
            batch = _channel(cut, hz, path, mode, codec, decoder, previous, upgrade, database)
        count = sum(map(len, (batch.calls, batch.positions, batch.messages, batch.observations)))
        active.job.rows(count)
        active.job.stage("decode", time.monotonic() - began, decoder=mode, results=count)
        active.job.outcome(mode, count, failed=bool(batch.retry))
        if batch.retry:
            active.error = "ExitCode"
            active.reported = True
        return batch


def _channel(
    cut: Cut,
    hz: int,
    path: Path,
    mode: str,
    codec: str,
    decoder: Decoder,
    previous: Batch | None,
    upgrade: bool = False,
    database: bool = False,
) -> Batch:
    if not path.stat().st_size:
        return Batch()
    iq = np.memmap(path, dtype=np.complex64, mode="r")
    try:
        return decode_channel(
            cut,
            hz,
            iq,
            mode,
            codec,
            decoder,
            work=path.parent,
            previous=previous,
            upgrade=upgrade,
            database=database,
        )
    except ReaderError as error:
        # No partial packets or artificial voice calls. A fresh pass reads the channel again.
        diagnostics.failure(error)
        return Batch(retry=[0])


def _canonical(mode: str) -> str:
    return {name: key for key, name in MODES.items()}.get(mode, mode)


def decode_channel(
    cut: Cut,
    hz: int,
    iq: IQ,
    mode: str = "auto",
    codec: str = "mp3",
    decoder: Decoder | None = None,
    *,
    work: Path,
    previous: Batch | None = None,
    upgrade: bool = False,
    database: bool = True,
    channel_rate: int | None = None,
) -> Batch:
    """Opt in to private content for one contiguous channel. Broadcast FM needs 240 kHz and other voice needs 48 kHz.

    Device modes use their bank rate unless channel_rate is supplied.
    Sample zero is cut.start. The source file is never reopened. Give each job a
    private staging directory. Publish the audio basenames in calls before saving
    the batch. Passing a previous batch returns only its retried stretches.
    Use upgrade to recover data for completed calls without replacing audio.
    Database output uses stable names, loose reports use descriptive names.
    """
    if iq.ndim != 1 or iq.dtype != np.complex64:
        raise ValueError("expected one complex64 channel")
    mode = _canonical(mode)
    if (
        mode not in analogue.PROFILES
        and mode not in FLAGS
        and mode not in ("auto", "aprs", *DATA_MODES)
    ):
        raise ValueError("unknown channel mode")
    if codec not in ("mp3", "aac", "wav") or hz <= 0 or cut.start.utcoffset() is None:
        raise ValueError("use mp3 or aac, positive Hz and a recording time with a UTC offset")
    work = work.resolve()
    if not work.is_dir() or work.stat().st_mode & 0o077:
        raise ValueError("channel work folder must be private")
    start_utc = cut.start.astimezone(UTC)
    batch = Batch()
    calls, positions = batch.calls, batch.positions
    if not iq.size or (previous is not None and not previous.retry and not upgrade):
        return batch

    if mode in DEVICES:
        rate = DEVICES[mode][1] if channel_rate is None else channel_rate
        if rate <= 0 or not database:
            raise ValueError("device modes need a positive rate and database output")
        for index, (delay, check, fields, name, version) in enumerate(
            device_packets(iq, rate, mode, start=start_utc, hz=hz, work=work)
        ):
            row = {
                "utc": (start_utc + timedelta(seconds=delay)).isoformat(),
                "frequency_hz": hz,
                "mode": mode,
                "sample_offset": cut.first + round(delay * cut.rate),
                "decoder": name,
                "decoder_version": str(version),
                "passed": bool(check),
                "check": check,
                "decoded": fields,
            }
            if mode == "sigfox":
                # Different carriers can start on the same input sample.
                row["event_index"] = fields["offset_hz"]
            if "frame_index" in fields and mode == "ardop":
                row["event_index"] = fields["frame_index"]
            if "slot_utc" in fields:
                row["event_index"] = fields["slot_index"]
            elif fields.get("timing") == "window":
                row["event_index"] = index
            if check:
                if (
                    mode in ("beacon-406", "beacon-406-sgb", "rs41", "dfm", "m10", "m20")
                    and "latitude" in fields
                ):
                    batch.positions.append(
                        dict(
                            row,
                            format=mode,
                            latitude=fields["latitude"],
                            longitude=fields["longitude"],
                            **(
                                {"altitude": fields["altitude_m"]} if "altitude_m" in fields else {}
                            ),
                        )
                    )
                else:
                    batch.messages.append(row)
            else:
                for key in ("modulation", "sync", "symbol_rate", "layout"):
                    if key in fields:
                        row[key] = fields[key]
                batch.observations.append(row)
        return batch

    if mode == "fusion-data":
        from airsweeper.listen.fusion import read

        return read(iq, cut, hz)

    if mode == "tetra-bsch":
        from airsweeper.listen.tetra import read

        return read(iq, cut, hz)

    if mode == "dstar-data":
        from airsweeper.listen.dstar import read

        return read(iq, cut, hz)

    if mode == "m17-data":
        from airsweeper.listen.m17 import read

        return read(iq, cut, hz)

    if mode in ("p25-data", "smartnet", "edacs", "dpmr-data", "nxdn-data"):
        from airsweeper.listen.control import read

        return read(iq, cut, hz, mode)

    dmr_rows = None
    privacy = []

    def dmr_data():
        rows = listen_dmr.read(iq, RATE, privacy=privacy)[0]
        for delay, check, fields in rows:
            if previous is not None and previous.data_saved and not upgrade:
                continue
            if "position_format" in fields:
                positions.append(
                    dict(
                        fields,
                        format=fields["position_format"],
                        frequency_hz=hz,
                        utc=(start_utc + timedelta(seconds=delay)).isoformat(),
                        sample_offset=cut.first + round(delay * cut.rate),
                    )
                )
            batch.messages.append(
                {
                    "utc": (start_utc + timedelta(seconds=delay)).isoformat(),
                    "sample_offset": cut.first + round(delay * cut.rate),
                    "frequency_hz": hz,
                    "mode": "dmr",
                    "check": check,
                    "passed": True,
                    "decoder": listen_dmr.NAME,
                    "decoder_version": listen_dmr.VERSION,
                    "decoded": fields,
                }
            )
        return rows

    if mode == "dmr-data":
        dmr_data()
        return batch
    if mode == "dmr" and database:
        dmr_rows = dmr_data()

    if mode in DATA_MODES:
        from airsweeper.listen_fields import PACKET_MODES, narrow, packets

        levels = {}
        module = reader(mode) if mode in PACKET_MODES else None
        if mode == "dcs":
            from airsweeper import listen_squelch

            events = listen_squelch.read(iq, RATE)[0]
        else:
            events = (packets if module else narrow)(iq, RATE, mode)
        copies: dict[tuple[int, str], int] = {}
        for delay, check, fields in events:
            metadata = {}
            if mode == "dcs":
                metadata = {
                    "sample_offset": cut.first + round(delay * cut.rate),
                    "decoder": fields["decoder"],
                    "decoder_version": fields["decoder_version"],
                }
            elif module:
                metadata.update(
                    decoder=module.NAME,
                    decoder_version=module.VERSION,
                    sample_offset=cut.first + round(delay * cut.rate),
                )
            elif mode == "mpt":
                from airsweeper import listen_mpt

                metadata.update(
                    decoder=listen_mpt.NAME,
                    decoder_version=listen_mpt.VERSION,
                    sample_offset=cut.first + round(delay * cut.rate),
                )
            if mode in ("pocsag", "flex"):
                # The writer already keys packets by checked bytes. Pages have no
                # frame_hex. Use immutable page fields and count only identical
                # copies at this sample. Decoder flags can depend on earlier pages.
                identity = listen_store.page_identity(fields)
                key = (cut.first + round(delay * cut.rate), identity)
                ordinal = copies.get(key, 0)
                copies[key] = ordinal + 1
                metadata["event_index"] = f"{identity}:{ordinal}"
                start = round(delay * RATE)
                stop = start + round(fields["time_window_s"] * RATE)
                if start not in levels:
                    power = analogue.mean_power(iq[start:stop])
                    levels[start] = round(10 * np.log10(max(power, 1e-15)), 2)
                metadata.update(width_hz=18000, level_db=levels[start])
            batch.messages.append(
                {
                    **metadata,
                    "utc": (start_utc + timedelta(seconds=delay)).isoformat(),
                    "frequency_hz": hz,
                    "mode": mode,
                    "check": check,
                    "passed": bool(check),
                    "decoded": fields,
                }
            )
        return batch

    def position(fix: Fix, base: int) -> None:
        when = start_utc + timedelta(seconds=(base + fix.sample) / RATE)
        positions.append(
            {
                "utc": when.isoformat(),
                "frequency_hz": hz,
                "format": fix.protocol,
                **(
                    {"time_basis": "range", "time_window_s": fix.window}
                    if fix.window is not None
                    else {}
                ),
                "latitude": fix.latitude,
                "longitude": fix.longitude,
            }
        )

    if (previous is None or upgrade) and mode in ("auto", "aprs"):
        for start, stop in stretches(iq):
            for fix in aprs(iq[start:stop]):
                position(fix, start)
    if mode == "aprs":
        return batch
    decoder = decoder or Dsd()
    fs = analogue.rate(mode)
    analogue_mode = mode in analogue.PROFILES
    intervals = analogue.intervals if analogue_mode else transmissions
    for tx in intervals(iq, mode):
        data_only = previous is not None and tx.first not in previous.retry
        if data_only and not upgrade:
            continue
        if tx.mode == "dmr" and dmr_rows is None:
            dmr_rows = dmr_data() if database else listen_dmr.read(iq, RATE, privacy=privacy)[0]
        nc, np_before = len(calls), len(positions)
        try:
            with tempfile.TemporaryDirectory(dir=work) as name:
                folder = Path(name)
                details = {}
                if analogue_mode:
                    decoded, details = analogue.render(folder, tx, iq)
                    fixes = []
                else:
                    decoded, fixes = decode(decoder, folder, tx, iq)
                if (
                    tx.mode == "dmr"
                    and not database
                    and not tx.encrypted
                    and not any(call.encrypted for call in decoded)
                ):
                    for at in range(tx.first, tx.stop, 4 * RATE):
                        data = iq[at : min(tx.stop, at + 5 * RATE)]
                        if data.size >= RATE // 4:
                            for fix in embedded(receive(data)):
                                if fix.sample < 4 * RATE:
                                    position(fix, at)
                for fix in fixes:
                    position(fix, tx.onset)
                if data_only:
                    continue
                parts = (
                    listen_dmr.voice_calls(decoded, dmr_rows, tx, privacy)
                    if tx.mode == "dmr"
                    else [(call, {}) for call in decoded]
                )
                for call, metadata in parts:
                    if not database:
                        metadata = {k: v for k, v in metadata.items() if k in FIELDS}
                    when = start_utc + timedelta(seconds=call.sample / fs)
                    status = "audio"
                    if call.encrypted:
                        status = "encrypted-skip"
                        metadata["sample_offset"] = cut.first + round(call.sample * cut.rate / fs)
                        diagnostics.log("skip", "Encrypted")
                    with diagnostics.phase("encode"):
                        file = _encode(folder, call, when, hz, tx.mode, codec, len(calls))
                    if file:
                        target = work / file
                        if database:
                            # Stable even if the process dies after linking the MP3
                            # but before the SQLite transaction commits.
                            with (folder / file).open("rb") as audio:
                                audio_digest = hashlib.file_digest(audio, "sha256").hexdigest()
                            token = hashlib.sha256(
                                repr(
                                    (
                                        listen_store.identity(cut.recording()),
                                        cut.first,
                                        cut.stop,
                                        hz,
                                        when,
                                        tx.mode,
                                        call.slot,
                                        audio_digest,
                                    )
                                ).encode()
                            ).hexdigest()[:20]
                            target = target.with_name(
                                f"{when:%Y%m%dT%H%M%S%f}Z_{hz}_{tx.mode}_{token}.{codec}"
                            )
                        else:
                            suffix = 0
                            while target.exists() or (work.parent / target.name).exists():
                                suffix += 1
                                target = target.with_name(f"{Path(file).stem}_{suffix}.{codec}")
                        (folder / file).chmod(0o600)
                        (folder / file).rename(target)
                        file = target.name
                    signal = iq[call.sample : min(tx.stop, call.sample + round(call.seconds * fs))]
                    power = analogue.mean_power(signal)
                    if analogue_mode:
                        details.update(
                            level_db=round(10 * np.log10(max(power, 1e-15)), 2),
                            sample_offset=cut.first + round(call.sample * cut.rate / fs),
                        )
                    else:
                        details.update(
                            time_basis=call.basis,
                            time_window_s=(tx.stop - tx.onset) / fs
                            if call.basis in ("elapsed", "range")
                            else None,
                        )
                    calls.append(
                        {
                            **details,
                            "utc": when.isoformat(),
                            "onset_utc": (start_utc + timedelta(seconds=tx.onset / fs))
                            .isoformat(timespec="microseconds")
                            .replace("+00:00", "Z"),
                            "seconds": call.seconds,
                            "frequency_hz": hz,
                            "dbfs": round(10 * np.log10(max(power, 1e-15)), 2),
                            "mhz": f"{hz / 1e6:.6f}",
                            "mode": MODES.get(tx.mode, tx.mode),
                            "status": status,
                            "receiver": _csv_text(cut.receiver),
                            "recording": _csv_text(cut.data.name),
                            **metadata,
                            "headers": call.headers,
                            "slot": call.slot,
                            "code": call.code,
                            "destination": call.talkgroup,
                            "source": call.source,
                            "encrypted": call.encrypted,
                            **(
                                {
                                    "event_index": listen_store.call_index(
                                        call.source, call.talkgroup
                                    )
                                }
                                if call.encrypted and database
                                else {}
                            ),
                            "file": file,
                        }
                    )
        except (ValueError, wave.Error, EOFError, FileNotFoundError) as error:
            diagnostics.failure(error)
            # Drop partial results from this decoder run. Its diagnostics may contain speech data.
            for row in calls[nc:]:
                if row["file"]:
                    (work / row["file"]).unlink(missing_ok=True)
            del calls[nc:]
            del positions[np_before:]
            if data_only:
                # An unsuccessful enrichment must leave the old checkpoint intact.
                raise ValueError("data replay failed") from None
            batch.retry.append(tx.first)
            calls.append(
                {
                    "utc": (start_utc + timedelta(seconds=tx.onset / fs)).isoformat(),
                    "seconds": (tx.stop - tx.onset) / fs,
                    "frequency_hz": hz,
                    "mhz": f"{hz / 1e6:.6f}",
                    "mode": MODES.get(tx.mode, tx.mode),
                    "status": "failed",
                    "receiver": _csv_text(cut.receiver),
                    "recording": _csv_text(cut.data.name),
                    "encrypted": None,
                    "file": "",
                }
            )
    return batch


STATE = ".listen.jsonl"
REPORTS = ("calls.jsonl", "calls.csv", "positions.jsonl", "positions.geojson")


def _resume(out: Path) -> dict[str, Batch]:
    if not (out / STATE).is_file():
        if any((out / name).exists() for name in REPORTS):
            raise ValueError("existing reports have no listen checkpoint")
        return {}
    batches = {}
    with (out / STATE).open() as stream:
        for line in stream:
            key, calls, positions, retry = json.loads(line)
            batches[key] = Batch(calls, positions, retry)
    return batches


def _publish(work: Path, out: Path, batches: dict[str, Batch]) -> None:
    # Commit the audio and compact checkpoint first. A new run can rebuild
    # all four public views if interrupted between their individual renames.
    for file in work.iterdir():
        if file.suffix in (".mp3", ".aac"):
            file.chmod(0o600)
            os.link(file, out / file.name)
            file.unlink()
    with (work / STATE).open("w") as stream:
        for key, batch in batches.items():
            print(
                json.dumps([key, batch.calls, batch.positions, batch.retry], allow_nan=False),
                file=stream,
            )
    (work / STATE).chmod(0o600)
    (work / STATE).replace(out / STATE)
    calls = [row for batch in batches.values() for row in batch.calls]
    positions = [row for batch in batches.values() for row in batch.positions]
    for name, rows in (("calls", calls), ("positions", positions)):
        rows.sort(key=lambda row: (row["utc"], row["frequency_hz"]))
        with (work / f"{name}.jsonl").open("w") as stream:
            for row in rows:
                print(json.dumps(row, allow_nan=False), file=stream)
    with (work / "calls.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(calls)
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [fix["longitude"], fix["latitude"]]},
            "properties": {
                k: fix[k]
                for k in ("utc", "frequency_hz", "format", "time_basis", "time_window_s")
                if k in fix
            },
        }
        for fix in positions
    ]
    (work / "positions.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, allow_nan=False)
    )
    for name in REPORTS:
        (work / name).chmod(0o600)
        (work / name).replace(out / name)


def listen(
    folder: Folder,
    paths: Sequence[Path],
    out: Path,
    frequencies: Sequence[int],
    mode: str,
    codec: str,
    after: datetime | None,
    before: datetime | None,
    decoder: Decoder | None = None,
    *,
    database: Path | None = None,
    save_data: bool = False,
) -> tuple[int, int, int, int]:
    if mode in DATA_MODES and not save_data:
        raise ValueError("packet mode needs --save-data and --database")
    if save_data and database is None:
        raise ValueError("--save-data needs --database")
    if database is not None and codec != "mp3":
        raise ValueError("database output needs MP3")
    if min(frequencies) <= 0 or (after and before and after >= before):
        raise ValueError("use positive frequencies and an increasing time interval")
    mode = _canonical(mode)
    workers = min(4, os.process_cpu_count() or 1)
    saved = skipped = positions = failed = 0
    with (
        workspace(out.resolve()) as work,
        ThreadPoolExecutor(workers) as pool,
        ExitStack() as stack,
    ):
        if mode not in DATA_MODES and mode != "aprs":
            voice = Dsd.program(mode)
            for program in (
                (voice, "ffmpeg")
                if decoder is None and mode not in analogue.PROFILES
                else ("ffmpeg",)
            ):
                if not shutil.which(program):
                    diagnostics.log("skip", "MissingTool")
                    raise ValueError(f"{program} is required for voice export")
        store = None
        if database is not None:
            store = stack.enter_context(
                listen_store.run(database, {"mode": mode, "save_data": save_data})
            )
            db, _ident = store
            db.execute(
                "CREATE TABLE IF NOT EXISTS listen_inputs(stamp TEXT PRIMARY KEY,checkpoint TEXT)"
            )
            batches = {
                k: Batch(**json.loads(row))
                for k, row in db.execute("SELECT key,batch FROM progress")
            }
        else:
            batches = _resume(out)
        published = False
        unreadable: set[Cut] = set()

        def fault(key: str, batch: Batch | None = None) -> None:
            # An unreadable folder has neither a frequency nor a time, so its
            # failure belongs in the checkpoint, never in the calls table.
            if batch is None:
                if batches.pop(key, None) is not None and store:
                    with store[0] as connection:
                        connection.execute("DELETE FROM progress WHERE key=?", (key,))
            else:
                batches[key] = batch
                if store:
                    with store[0] as connection:
                        connection.execute(
                            "INSERT OR REPLACE INTO progress VALUES (?,?)",
                            (key, json.dumps(vars(batch), allow_nan=False)),
                        )

        def header(path: Path, ok: bool) -> None:
            nonlocal failed
            key = "header:" + hashlib.sha256(os.fsencode(path)).hexdigest()
            if ok:
                fault(key)
                return
            with diagnostics.operation(None, diagnostics.token()) as active:
                if active:
                    active.error = "DamagedInput"
                diagnostics.log("skip", "DamagedInput")
            failed += 1
            fault(
                key,
                Batch(
                    calls=[
                        {
                            "utc": "",
                            "frequency_hz": None,
                            "status": "failed",
                            "recording": _csv_text(path.name),
                            "file": "",
                        }
                    ]
                ),
            )

        # A narrow voice slice must never hide a wider packet recording.
        selection = {"minimum_width": DEVICES[mode][1] // 2} if mode in DEVICES else {}
        for cut, wanted in find(
            folder,
            paths,
            sorted(set(frequencies)),
            after,
            before,
            report=header,
            unreadable=unreadable,
            required_width=analogue.PROFILES[mode][0] if mode == "broadcast-fm" else 0,
            **selection,
        ):
            with diagnostics.operation(None, diagnostics.token()) as active, telemetry.queued():
                pending = wanted
                # Keep a read failure separate from a partially decoded channel.
                # A replacement file gets a new fingerprint but clears the old fault.
                faults = {
                    hz: "input:"
                    + hashlib.sha256(
                        repr((cut.data, cut.start, hz, mode, codec)).encode()
                    ).hexdigest()
                    for hz in wanted
                }
                try:
                    keys = {
                        hz: _checkpoint(cut, hz, mode, codec, batches, out if store else None)
                        for hz in wanted
                    }
                    if store:
                        stamps = keys.copy()
                        for hz, stamp in stamps.items():
                            cached = (
                                store[0]
                                .execute(
                                    "SELECT checkpoint FROM listen_inputs WHERE stamp=?", (stamp,)
                                )
                                .fetchone()
                            )
                            key = keys[hz] = cached[0] if cached else stamp
                            old = batches.get(key)
                            if old and any(
                                v.get("file") and not (out / v["file"]).is_file() for v in old.calls
                            ):
                                batches.pop(key)
                    pending = [
                        hz
                        for hz, key in keys.items()
                        if key not in batches
                        or batches[key].retry
                        or (save_data and not batches[key].data_saved)
                    ]
                    if not pending:
                        diagnostics.log("skip", "AlreadyDone")
                        for key in faults.values():
                            fault(key)
                        continue
                    with diagnostics.phase("cut"):
                        output_rate = DEVICES[mode][1] if mode in DEVICES else analogue.rate(mode)
                        if output_rate != RATE:
                            files = extract(cut, pending, work, max(1, workers - 1), output_rate)
                        else:
                            files = extract(cut, pending, work, max(1, workers - 1))
                    if store:
                        # Archiving may change the target inode and mtime. Hash the
                        # already extracted channel, never reread the wide recording.
                        needed = []
                        inputs = []
                        for hz, path in zip(pending, files, strict=True):
                            stamp = stamps[hz]
                            if stamp != _checkpoint(cut, hz, mode, codec, batches, out):
                                raise ValueError("recording changed during extraction")
                            with path.open("rb") as channel:
                                digest = hashlib.file_digest(channel, "sha256").hexdigest()
                            prefix, settings, _ = stamp.rsplit(":", 2)
                            key = keys[hz] = (
                                prefix
                                + ":"
                                + hashlib.sha256((settings + digest).encode()).hexdigest()
                            )
                            with store[0] as db:
                                db.execute(
                                    "INSERT OR REPLACE INTO listen_inputs VALUES (?,?)",
                                    (stamp, key),
                                )
                            old = batches.get(key)
                            if (
                                old
                                and not old.retry
                                and (old.data_saved or not save_data)
                                and all(
                                    not v.get("file") or (out / v["file"]).is_file()
                                    for v in old.calls
                                )
                            ):
                                path.unlink()
                                fault(faults[hz])
                                continue
                            needed.append(hz)
                            inputs.append(path)
                        pending, files = needed, inputs
                        if not pending:
                            continue
                except (OSError, ValueError, EOFError, zstd.ZstdError) as error:
                    # An output or scratch failure is fatal for the whole export.
                    if isinstance(error, OSError) and (
                        error.errno in (errno.ENOSPC, errno.EDQUOT)
                        or (error.filename and Path(error.filename) != cut.data)
                    ):
                        raise
                    if active:
                        active.error = error
                    diagnostics.log("skip", "DamagedInput")
                    unreadable.add(cut)
                    for hz in pending:
                        fault(
                            faults[hz],
                            Batch(
                                calls=[
                                    {
                                        "utc": cut.start.isoformat(),
                                        "frequency_hz": hz,
                                        "mhz": f"{hz / 1e6:.6f}",
                                        "status": "failed",
                                        "recording": _csv_text(cut.data.name),
                                        "receiver": _csv_text(cut.receiver),
                                        "file": "",
                                    }
                                ]
                            ),
                        )
                    failed += len(pending)
                    if not store:
                        _publish(work, out, batches)
                    published = True
                    continue
                if active:
                    active.seconds = (
                        files[0].stat().st_size / np.dtype(np.complex64).itemsize / output_rate
                    )
                jobs = [
                    pool.submit(
                        _worker,
                        diagnostics.token(),
                        cut,
                        hz,
                        path,
                        mode,
                        codec,
                        decoder or Dsd(),
                        batches.get(keys[hz]),
                        save_data and keys[hz] in batches and not batches[keys[hz]].data_saved,
                        store is not None,
                    )
                    for hz, path in zip(pending, files, strict=True)
                ]
                for hz, job, path in zip(pending, jobs, files, strict=True):
                    batch = job.result()
                    path.unlink()
                    positions += len(batch.positions)
                    saved += sum(row["status"] == "audio" for row in batch.calls)
                    skipped += sum(row["status"] == "encrypted-skip" for row in batch.calls)
                    failed += len(batch.retry)
                    if batch.retry and active:
                        active.error = "ExitCode"
                        active.reported = True
                    if old := batches.get(keys[hz]):
                        batch.calls.extend(row for row in old.calls if row["status"] != "failed")
                        if save_data or not store:
                            batch.positions.extend(old.positions)
                    batch.data_saved = save_data
                    batches[keys[hz]] = batch
                with diagnostics.phase("write"):
                    if store:
                        for file in (*work.glob("*.mp3"), *work.glob("*.ppm")):
                            file.chmod(0o600)
                            try:
                                os.link(file, out / file.name)
                            except FileExistsError:
                                existing = out / file.name
                                if (
                                    existing.is_symlink()
                                    or not existing.is_file()
                                    or existing.read_bytes() != file.read_bytes()
                                ):
                                    raise ValueError("conflicting media at output path") from None
                            file.unlink()
                        for hz in pending:
                            key = keys[hz]
                            b = batches[key]
                            prefix = key.rsplit(":", 1)[0] + ":"
                            prior = [k for k in batches if k != key and k.startswith(prefix)]
                            if b.retry and prior:
                                # An incomplete replacement must leave the last good window intact.
                                batches.pop(key)
                                continue
                            if not save_data:
                                b.positions.clear()
                                b.messages.clear()
                            metadata = cut.recording()
                            listen_store.save_batch(
                                store, out, metadata, keys[hz], vars(b), clear_fault=faults[hz]
                            )
                            for k in prior:
                                batches.pop(k, None)
                            batches.pop(faults[hz], None)
                    else:
                        for key in faults.values():
                            fault(key)
                        _publish(work, out, batches)
            published = True
        if not published and not store:
            _publish(work, out, batches)
    return saved, skipped, positions, failed
