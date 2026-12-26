"""Process boundary for offline voice readers. No decoder log leaves its private directory."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import wave
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
from scipy import signal

from airsweeper.diagnostics import run_program
from airsweeper.listen import frames as speech
from airsweeper.listen.bank import IQ, RATE
from airsweeper.listen.positions import Fix, checked
from airsweeper.listen.sync import Transmission

FLAGS = {
    "dmr": "s",
    "dpmr": "m",
    "nxdn48": "i",
    "nxdn96": "n",
    "p25-1": "1",
    "p25-2": "2",
    "ysf": "y",
    "dstar": "d",
    "m17": "z",
    "x2-tdma": "x",
}


@dataclass(frozen=True)
class Call:
    wav: Path | None
    sample: int
    seconds: float
    slot: int | None = None
    talkgroup: str = ""
    source: str = ""
    code: str = ""
    encrypted: bool | None = None
    headers: int | None = None
    basis: str = "onset"
    frames: bytes = field(default=b"", repr=False)


class Decoder(Protocol):
    rate: int
    input: Literal["fm", "iq"]

    def command(self, mode: str, path: Path) -> list[str]: ...
    def read(self, folder: Path, tx: Transmission) -> tuple[list[Call], list[Fix]]: ...


def run(command: list[str], folder: Path, seconds: float) -> None:
    # Decoder diagnostics may contain content. Never include them in errors.
    try:
        with (folder / "diagnostics").open("wb") as log:
            run_program(
                command,
                cwd=folder,
                env={**os.environ, "HOME": str(folder), "XDG_CONFIG_HOME": str(folder)},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=max(30, seconds * 4),
            )
    except subprocess.CalledProcessError as error:
        raise ValueError(f"{command[0]} exited with status {error.returncode}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{command[0]} timed out") from error


def decode(
    decoder: Decoder, folder: Path, tx: Transmission, iq: IQ
) -> tuple[list[Call], list[Fix]]:
    if tx.encrypted and tx.mode != "dmr":
        return [Call(None, tx.onset, (tx.stop - tx.onset) / RATE, encrypted=True)], []
    data = iq[tx.first : tx.stop]
    if decoder.rate != RATE:
        data = signal.resample_poly(data, decoder.rate, RATE)
    if decoder.input == "iq":
        name = Path("input.iq")
        data.astype("<c8").tofile(folder / name)
    else:
        name = Path("input.wav")
        with wave.open(str(folder / name), "wb") as out:
            out.setparams((1, 2, decoder.rate, 0, "NONE", ""))
            # Supply a lead-in for sync acquisition even when the cut begins inside a call.
            out.writeframesraw(bytes(decoder.rate // 5))
            for first in range(1, data.size, decoder.rate * 10):
                part = data[first - 1 : first + decoder.rate * 10]
                fm = np.angle(part[1:] * part[:-1].conj())
                out.writeframesraw(
                    np.clip(fm * (decoder.rate * 4 / np.pi), -32767, 32767).astype("<i2").tobytes()
                )
            out.writeframes(bytes(decoder.rate))
    seconds = data.size / decoder.rate
    if isinstance(decoder, Dsd) and tx.mode != "m17":
        (folder / ".voice").mkdir(mode=0o700)
    if tx.mode == "ysf" and isinstance(decoder, Dsd) and (neo := shutil.which("dsd-neo")):
        # Neo retains short Fusion fragments lost by FME. Its command must not
        # go through the resident FME pool, which ignores the executable name.
        (folder / "calls").mkdir()
        run(
            [
                str(Path(neo).absolute()),
                "-J",
                "events",
                "-o",
                "null",
                "-fy",
                "-Z",
                "-7",
                "./calls",
                "-P",
                "-i",
                str(name),
            ],
            folder,
            seconds,
        )
    else:
        execute = getattr(decoder, "execute", run)
        command = decoder.command(tx.mode, name)
        try:
            execute(command, folder, seconds)
        except ValueError as error:
            if (
                tx.mode != "dmr"
                or not isinstance(decoder, Dsd)
                or not isinstance(error.__cause__, (subprocess.TimeoutExpired, TimeoutError))
            ):
                raise
            # A killed reader can leave partial WAVs, events and voice records.
            # Share only the input with one fresh attempt inside the caller's scratch folder.
            retry = folder / "retry"
            retry.mkdir(mode=0o700)
            (retry / ".voice").mkdir(mode=0o700)
            os.link(folder / name, retry / name)
            folder = retry
            execute(command, folder, seconds)
    calls, fixes = decoder.read(folder, tx)
    if isinstance(decoder, Dsd) and (
        fixes or (calls and tx.mode == "dmr" and tx.stop - tx.first > RATE)
    ):
        return _locate(tx, iq, calls, fixes)
    return calls, fixes


def _locate(
    tx: Transmission, iq: IQ, calls: list[Call], fixes: list[Fix]
) -> tuple[list[Call], list[Fix]]:
    """Use checked frames on the recording clock. DSD logs carry no sample offsets."""
    from airsweeper import listen_dmr
    from airsweeper.listen import dstar, fusion, m17

    samples: dict[tuple[float, float], list[int]] = defaultdict(list)
    headers = defaultdict(list)
    part = iq[tx.first : tx.stop]
    if tx.mode == "dmr":
        frames = ((round(delay * RATE), data) for delay, _, data in listen_dmr.read(part, RATE)[0])
    elif fixes and tx.mode in ("dstar", "ysf", "m17"):
        frames = {"dstar": dstar.frames, "ysf": fusion.frames, "m17": m17.frames}[tx.mode](part)
    else:
        return calls, fixes
    for offset, fields in frames:
        at = tx.first + offset
        if "latitude" in fields and fields.get("type") != "nmea":
            samples[fields["latitude"], fields["longitude"]].append(at)
        if fields.get("type") == "voice link header" and not fields.get("protected"):
            pair = str(fields["source"]), str(fields["destination"])
            headers[pair].append((at, fields))
    timed = []
    for call in calls:
        pair = call.source, call.talkgroup
        starts = []
        previous = -RATE
        for at, fields in headers.get(pair, []):
            if not listen_dmr.matches_identity(call, fields):
                continue
            if at - previous > RATE // 2:
                starts.append(at)
            previous = at
        if (
            len(starts) == 1
            and not call.encrypted
            and sum((c.source, c.talkgroup) == pair for c in calls) == 1
        ):
            call = replace(call, sample=starts[0], basis="link")
        timed.append(call)
    placed = []
    for fix in fixes:
        offsets = samples.get((fix.latitude, fix.longitude), [])
        if offsets:
            placed.extend(replace(fix, sample=s - tx.onset) for s in offsets)
        else:
            placed.append(replace(fix, window=(tx.stop - tx.onset) / RATE))
    return timed, placed


def _id(value: str) -> str:
    clean = re.sub("[^A-Za-z0-9_-]", "_", value).strip("_-")[:40]
    return str(int(clean)) if clean.isdecimal() else clean


def _length(path: Path) -> float:
    with wave.open(str(path), "rb") as wav:
        return wav.getnframes() / wav.getframerate()


ENCRYPTED_EVENT = re.compile(r"(?:^|;)\s*ENC;")
EVENT_SLOT = re.compile(r";\s*Slot ([12]);\s*$")
PAIR = re.compile(r"TGT[:=] *([^; ]+).*?SRC[:=] *([^; ]+)")
CODE = re.compile(r"\b(CC|CAN|NAC|RAN): *([0-9A-F]+)")
SLOT = re.compile(r"\b(SLOT|VCH) ([012])(?: -)? TG[T]?[:=] *(\d+);? SRC[:=]? *(\d+)")
WAV = re.compile(r"_TGT_(.+?)_SRC_(.+)\.wav$")


class Dsd:
    """dsd-fme audio_work, per-call mono WAVs. -V only controls playback, not the WAV writer."""

    rate = RATE
    input: Literal["fm", "iq"] = "fm"

    @staticmethod
    def program(mode: str) -> str:
        if mode == "ysf" and shutil.which("dsd-neo"):
            return "dsd-neo"
        if mode != "m17" and shutil.which("dsd-fme-neo"):
            return "dsd-fme-neo"
        return "dsd-fme"

    def command(self, mode: str, path: Path) -> list[str]:
        return [
            self.program(mode),
            "-f" + FLAGS[mode],
            "-i",
            str(path),
            "-o",
            "null",
            "-7",
            "calls",
            "-P",
            "-J",
            "events",
            "-Z",
        ]

    def read(self, folder: Path, tx: Transmission) -> tuple[list[Call], list[Fix]]:
        log = re.sub(r"\x1b\[[0-9;]*m", "", (folder / "diagnostics").read_text(errors="replace"))
        events = (folder / "events").read_text(errors="replace")
        slots: dict[tuple[str, str], list[int]] = defaultdict(list)
        headers: dict[tuple[str, str], int] = defaultdict(int)
        encrypted = set()
        codes = {}
        dmr_events = defaultdict(set)
        for line in log.splitlines():
            if slot := SLOT.search(line):
                pair = (_id(slot[3]), _id(slot[4]))
                headers[pair] += 1
                number = int(slot[2]) + (slot[1] == "VCH")
                if number not in slots[pair]:
                    slots[pair].append(number)
        for line in events.splitlines():
            if match := PAIR.search(line):
                pair = (_id(match[1]), _id(match[2]))
                code = CODE.search(line)
                label = code[1] + " " + code[2] if code else ""
                event_slot = 0
                if tx.mode == "dmr":
                    if suffix := EVENT_SLOT.search(line):
                        event_slot = int(suffix[1])
                    dmr_events[pair].add((event_slot, label))
                elif label:
                    codes[pair] = label
                if ENCRYPTED_EVENT.search(line):
                    encrypted.add((pair, event_slot, label if tx.mode == "dmr" else ""))
        # Free-form diagnostics can mention a damaged frame or a different
        # slot. Only a per-call decoder event can identify the affected WAV.
        indication = None if tx.mode == "dmr" else tx.encrypted
        calls = []
        wave_indices = defaultdict(list)
        elapsed: dict[int | None, float] = defaultdict(float)
        files = sorted((folder / "calls").glob("*.wav"), key=speech.order)
        for wav in files:
            seconds = _length(wav)
            if seconds <= 0:
                continue
            name = WAV.search(wav.name)
            pair = (_id(name[1]), _id(name[2])) if name else ("", "")
            slot = slots[pair][0] if slots[pair] else None
            if len(slots[pair]) > 1:
                slots[pair].pop(0)
            wave_code = codes.get(pair, "")
            if tx.mode == "dmr":
                hints = dmr_events[pair]
                numbers = {number for number, _ in hints if number}
                if not slot and len(numbers) == 1:
                    slot = numbers.pop()
                colours = {
                    label for number, label in hints if label and (not number or number == slot)
                }
                wave_code = colours.pop() if len(colours) == 1 else ""
            wave_indices[pair].append(len(calls))
            sample = tx.onset + round(elapsed[slot] * RATE)
            elapsed[slot] += seconds
            calls.append(
                Call(
                    wav,
                    sample,
                    seconds,
                    slot,
                    *pair,
                    wave_code,
                    indication,
                    headers.get(pair),
                    "elapsed" if sample != tx.onset else "onset",
                )
            )
        for pair, event_slot, label in sorted(encrypted):
            # DSD events have no recording time. A repeated pair
            # cannot tell us which WAV the event belongs to.
            indices = wave_indices[pair]
            if tx.mode == "dmr":
                indices = [
                    i
                    for i in indices
                    if (not event_slot or calls[i].slot == event_slot)
                    and (not label or calls[i].code == label)
                ]
            if len(indices) == 1 and all(v not in ("", "0") for v in pair):
                i = indices[0]
                calls[i] = replace(calls[i], wav=None, encrypted=True)
                continue
            calls.append(
                Call(
                    None,
                    tx.onset,
                    (tx.stop - tx.onset) / RATE,
                    event_slot or (slots[pair][0] if slots[pair] else None),
                    *pair,
                    label or codes.get(pair, ""),
                    True,
                    basis="range" if tx.mode == "dmr" else "onset",
                )
            )
        if tx.mode == "ysf" and not encrypted and not tx.encrypted:
            matched = speech.fusion(log, [round(c.seconds * 8000) for c in calls])
            if matched:
                calls = [replace(c, frames=data) for c, data in zip(calls, matched, strict=True)]
        calls = [
            replace(c, frames=speech.capture(c.wav, round(c.seconds * 8000)))
            if c.wav and not c.frames and not c.encrypted
            else c
            for c in calls
        ]
        fixes = (
            []
            if tx.encrypted or (tx.mode == "dmr" and encrypted)
            else list(dict.fromkeys(checked(tx.mode, log)))
        )
        return calls, fixes
