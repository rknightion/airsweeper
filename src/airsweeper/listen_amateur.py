"""Private amateur text and pictures. ITU-R M.1677, ITU-T S.1, PSK31, WSJT-X and SSTV Handbook."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile

from airsweeper.channel import Channel
from airsweeper.detectors import amateur
from airsweeper.detectors.base import Context
from airsweeper.listen_devices import FAMILIES, FLDIGI
from airsweeper.listen_readers import ReaderError
from airsweeper.model import Candidate, Span

NAME = "listen_amateur"
VERSION = 3
SSTV_LOOKAHEAD_S = 296
_TEXT = {"cw": amateur.Cw, "rtty": amateur.Rtty, "psk31": amateur.Psk31}
_WSJT = {
    "js8": ("A", 15),
    "js8-fast": ("B", 10),
    "js8-turbo": ("C", 6),
    "js8-slow": ("E", 30),
    "js8-ultra": ("I", 4),
    "fst4": ("7", 60),
    "fst4w": ("W", 120),
    "ft8": ("8", 15),
    "ft4": ("5", 7.5),
    "jt4": ("4", 60),
    "jt65": ("6", 60),
    "jt9": ("9", 60),
    "q65": ("3", 60),
    "msk144": ("k", 15),
    "wspr": ("", 120),
}
MODES = tuple(FAMILIES["amateur"])


def _measure(name, value, unit):
    return {"name": name, "value": value, "unit": unit}


def _text(iq, rate, mode):
    detector = _TEXT[mode]()
    size = rate * (20 if mode == "cw" else 12)
    for pos in range(0, len(iq), size):
        x = iq[pos : pos + size]
        if len(x) < 2 * rate or not x.any():
            continue
        spans = (Span(0, len(x) / rate),)
        candidate = Candidate(0, -2500, 2500, 0, 0, 0, 1, spans)
        channel = Channel(candidate, rate, x, spans, 0)
        for hit in detector.examine(channel, Context(0, rate, channel.seconds)):
            if not hit.content or not hit.content[0].strip():
                continue
            metrics = [
                _measure(k, hit.facts[k], unit)
                for k, unit in (("speed", "words/min"), ("rate", "baud"), ("shift", "Hz"))
                if k in hit.facts
            ]
            yield (
                pos / rate,
                None,
                {
                    "type": mode,
                    "text": hit.content[0],
                    "detector_score": float(hit.score),
                    "certainty": "measured",
                    "measurements": metrics,
                    "duration_s": channel.seconds,
                    "modulation": mode,
                    **({"symbol_rate": hit.facts["rate"]} if "rate" in hit.facts else {}),
                },
            )


def _fm_ident(iq, rate):
    # FM repeater identifiers key a tone, leaving the RF carrier on.
    for pos in range(0, len(iq), 20 * rate):
        x = iq[pos : pos + 20 * rate]
        if len(x) < 2 * rate:
            continue
        step = np.angle(x[1:] * x[:-1].conj())
        if abs(np.median(step)) * rate / (2 * np.pi) > 2400:
            continue
        audio = signal.resample_poly(step, 12000, rate)
        filt = signal.butter(4, (300, 2400), fs=12000, btype="bandpass", output="sos")
        tone = signal.hilbert(signal.sosfilt(filt, audio)).astype("c8")
        for delay, _, data in _text(tone, 12000, "cw"):
            freq = float(np.argmax(abs(np.fft.fft(tone))) * 12000 / len(tone))
            if not 300 <= freq <= 2400:
                continue
            data.update(type="Morse identification", modulation="FM")
            data["measurements"].append(_measure("tone", freq, "Hz"))
            data["parties"] = [
                {"scheme": "callsign", "role": "heard", "value": word}
                for word in dict.fromkeys(data["text"].split())
                if re.fullmatch(r"[A-Z]{1,2}\d[A-Z]{1,4}", word)
            ]
            yield pos / rate + delay, None, data


def _fldigi(iq, rate, mode):
    # Benchmark builds feed WAV samples directly to the modem at its native rate.
    native = 8000
    if mode in (
        "mfsk11",
        "mfsk22",
        "dominoex5",
        "dominoex11",
        "dominoex22",
        "dominoex44",
        "dominoex88",
        "thor5",
        "thor11",
        "thor22",
        "thor44",
    ):
        native = 11025
    if mode == "thor56" or mode.startswith("8psk"):
        native = 16000
    for pos in range(0, len(iq), 60 * rate):
        x = iq[pos : pos + 60 * rate]
        if len(x) < rate * 2:
            continue
        # One centred channel. Suppress noise before invoking a modem with no CRC.
        f, p = signal.welch(x, rate, nperseg=rate // 2, return_onesided=False)
        centre = float(p[abs(f) < 1100].mean())
        floor = max(1e-20, float(p[(abs(f) > 1600) & (abs(f) < 3000)].mean()))
        if centre < 4 * floor:
            continue
        y = signal.resample_poly(x, native, rate)
        audio = (y * np.exp(2j * np.pi * 1500 / native * np.arange(len(y)))).real
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "in.wav"
            out = Path(folder) / "out"
            wavfile.write(
                wav, native, (audio * (30000 / max(1e-12, float(abs(audio).max())))).astype("<i2")
            )

            def run(*args):
                return subprocess.run(
                    ["fldigi-benchmark", *args],
                    cwd=folder,
                    env={**os.environ, "HOME": folder},
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=25,
                    check=True,
                )

            try:
                version = run("--version")
                if b"fldigi 4.2.10" not in (version.stdout + version.stderr).splitlines():
                    raise ReaderError("expected fldigi 4.2.10 benchmark build")
                run(
                    "--home-dir",
                    folder,
                    "--benchmark-modem",
                    str(FLDIGI[mode]),
                    "--benchmark-frequency",
                    "1500",
                    "--benchmark-input",
                    str(wav),
                    "--benchmark-output",
                    str(out),
                )
                text = out.read_bytes().decode("utf-8", errors="replace").strip()
            except OSError, subprocess.SubprocessError:
                raise ReaderError("fldigi benchmark failed") from None
        if len(text) < 6 or not re.search(r"[a-zA-Z]{3}", text):
            continue
        printable = sum(ch.isprintable() and ch != "�" for ch in text) / len(text)
        if printable < 0.9:
            continue
        yield (
            pos / rate,
            None,
            {
                "type": mode,
                "text": text,
                "certainty": "measured",
                "modulation": mode,
                "printable_fraction": printable,
                "program": "fldigi 4.2.10",
                "measurements": [
                    _measure("in_band_contrast", float(10 * np.log10(centre / floor)), "dB")
                ],
            },
        )


def _run(audio, slot, mode, hz):
    flag, period = _WSJT[mode]
    filename = datetime.fromtimestamp(slot, UTC).strftime("%y%m%d_%H%M%S.wav")
    args = (
        ["wsprd", "-H", "-f", str(hz / 1e6)]
        if mode == "wspr"
        else ["jt9", "-" + flag, "-p", str(round(period)), "-m", "1"]
    )
    if mode.startswith("js8"):
        args = ["js8", "-8", "-b", flag, "-m", "1"]
    with tempfile.TemporaryDirectory() as folder:
        wavfile.write(Path(folder) / filename, 12000, audio)
        try:
            result = subprocess.run(
                [*args, filename],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=45,
                check=True,
                env={**os.environ, "OMP_NUM_THREADS": "1"},
            )
        except OSError, subprocess.SubprocessError:
            raise ReaderError("WSJT-X decoder failed") from None
        return result.stdout.decode("ascii", errors="replace").splitlines()


# JS8Call 2.2 file decoder and JS8Py run outside the reader process.
_JS8_PARSE = """
import json,sys
from js8py import Js8
from js8py.message import Js8Message
line=sys.stdin.readline()
msg=Js8Message(line)
frame=Js8().parse_message(line)
raw=int("".join(map(str,msg.bits)),2).to_bytes(9,"big")
print(json.dumps(dict(text=str(frame),frame_hex=raw.hex(),thread=int(msg.thread_type),
    variant=type(frame).__name__,source=getattr(frame,"source",{}).get("callsign"),
    destination=getattr(frame,"destination",{}).get("callsign"),locator=getattr(frame,"grid",None),
    command=getattr(frame,"cmd",None),report=getattr(frame,"snr",None))))
"""


def _js8(line):
    try:
        result = subprocess.run(
            ["python3", "-I", "-c", _JS8_PARSE],
            input=line.encode("ascii"),
            capture_output=True,
            timeout=8,
            check=True,
        )
        return json.loads(result.stdout)
    except OSError, subprocess.SubprocessError, ValueError:
        raise ReaderError("JS8 frame parser failed") from None


def _directed(words, fields, parties, metrics):
    if len(words) != 3:
        return
    to, sender, exchange = words

    def call(word):
        return re.fullmatch(r"[A-Z0-9/]+\d[A-Z]+(?:/[A-Z0-9]+)?", word)

    if not call(sender) or not (to == "CQ" or call(to)):
        return
    if exchange in ("RRR", "RR73", "73"):
        fields["acknowledgement"] = exchange
    elif re.fullmatch("[A-R]{2}[0-9]{2}", exchange):
        fields["locator"] = exchange
    elif re.fullmatch(r"R?[+-]\d{2}", exchange):
        fields["report"] = exchange
        metrics.append(_measure("report", int(exchange.removeprefix("R")), "dB"))
    else:
        return
    parties.append({"scheme": "callsign", "role": "sender", "value": sender})
    if to != "CQ":
        parties.append({"scheme": "callsign", "role": "receiver", "value": to})


def _slots(iq, rate, mode, start, hz):
    period = _WSJT[mode][1]
    epoch = start.timestamp()
    slot = epoch - epoch % period
    while slot < epoch + len(iq) / rate:
        offset = round((slot - epoch) * rate)
        left = max(0, offset)
        right = min(len(iq), offset + round(period * rate))
        when = slot
        slot += period
        if right - left < period * rate * 0.8:
            continue
        # USB dial frequency. Reject the lower sideband before taking real audio.
        x = signal.resample_poly(iq[left:right], 12000, rate)
        rot = np.exp(-2j * np.pi * 2000 / 12000 * np.arange(len(x)))
        band = signal.sosfilt(signal.butter(7, 1900, fs=12000, output="sos"), x * rot)
        sound = (band * rot.conj()).real
        audio = np.zeros(round(period * 12000), "<i2")
        a = round((left - offset) * 12000 / rate)
        part = sound[: len(audio) - a]
        audio[a : a + len(part)] = part * (30000 / max(1e-12, float(abs(part).max())))
        for index, line in enumerate(_run(audio, when, mode, hz)):
            row = line.split()
            if len(row) < 6 or not re.fullmatch(r"\d{4,6}", row[0]) or line.rstrip().endswith("?"):
                continue
            try:
                snr, dt, freq = int(row[1]), float(row[2]), float(row[3])
            except ValueError:
                continue
            if not np.isfinite([dt, freq]).all():
                continue
            parties = []
            metrics = [_measure("snr", snr, "dB"), _measure("time_offset", dt, "s")]
            fields = {}
            if mode.startswith("js8"):
                if (
                    len(line) < 46
                    or row[4] != _WSJT[mode][0]
                    or not re.fullmatch(r"[a-zA-Z0-9+\-]{12}", row[5])
                    or line[45] not in "01234567"
                ):
                    continue
                fields = _js8(line)
                fields["layout"] = "JS8 72 payload bits, MSB first"
                text = fields.pop("text")
                for key, role in (("source", "sender"), ("destination", "receiver")):
                    if fields.get(key):
                        parties.append({"scheme": "callsign", "role": role, "value": fields[key]})
            elif mode == "wspr":
                if len(row) != 8 or not row[-2].isdigit():
                    continue
                text = " ".join(row[4:7])
                try:
                    metrics.extend(
                        [
                            _measure("drift", int(row[7]), "Hz/min"),
                            _measure("power", int(row[6]), "dBm"),
                        ]
                    )
                except ValueError:
                    continue
                freq = freq * 1e6 - hz
                fields["locator"] = row[5]
                parties.append({"scheme": "callsign", "role": "sender", "value": row[4]})
            else:
                if mode == "q65" and re.fullmatch(r"q\d+", row[-1]):
                    fields["quality"] = row.pop()
                text = " ".join(row[5:])
                if len(row[4]) != 1 or not re.search("[A-Za-z0-9]", text):
                    continue
                fields["marker"] = row[4]
                _directed(row[5:], fields, parties, metrics)
            metrics.append(_measure("frequency_offset", freq, "Hz"))
            check = (
                "WSJT-X LDPC and CRC" if mode in ("ft8", "ft4", "msk144", "fst4", "fst4w") else None
            )
            if mode.startswith("js8"):
                check = "JS8 LDPC and CRC-12"
            yield (
                left / rate,
                check,
                {
                    "text": text,
                    "type": mode,
                    "snr_db": snr,
                    "parties": parties,
                    "frequency_hz": hz + freq,
                    "slot_index": index,
                    "slot_utc": datetime.fromtimestamp(when, UTC).isoformat(),
                    "measurements": metrics,
                    "certainty": "decoded" if check else "measured",
                    **fields,
                },
            )


def _wsjt(iq, rate, mode, start, hz):
    # A truncated recorder timestamp precedes the first retained sample.
    # Try a later origin only for an empty pass, keeping decoder DT separate.
    from datetime import timedelta

    for correction in (0, 1):
        found = False
        contacts = {}
        for delay, check, item in _slots(iq, rate, mode, start + timedelta(seconds=correction), hz):
            found = True
            item["clock_trial_s"] = correction
            if len(item["parties"]) == 2:
                pair = tuple(sorted(p["value"] for p in item["parties"]))
                last, chain = contacts.get(pair, (-300, []))
                if delay - last > 180:
                    chain = []
                chain = [*chain[-15:], item["slot_utc"]]
                contacts[pair] = (delay, chain)
                item["contact_slots"] = chain
            yield delay, check, item
        if found or mode not in ("ft8", "ft4", "msk144", "fst4", "fst4w"):
            break


def _offline(sound, fs, args):
    with tempfile.TemporaryDirectory() as folder:
        samples = (sound * (15000 / max(1e-12, float(abs(sound).max())))).astype("<i2")
        wavfile.write(Path(folder) / "input.wav", fs, samples)
        try:
            result = subprocess.run(
                args,
                cwd=folder,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
                check=True,
                env={**os.environ, "HOME": folder},
            )
        except OSError, subprocess.SubprocessError:
            raise ReaderError("offline packet decoder failed") from None
        return re.sub(r"\x1b\[[0-9;]*[mJ]", "", result.stdout.decode("ascii", errors="replace"))


def _direwolf(x, rate, mode):
    from airsweeper.listen_packet import fields

    speed = int(mode.split("-")[1])
    args = ["atest", "-B", str(speed), "-h", "-F", "0"]
    if speed == 2400:
        args.append("-J" if mode.endswith("-j") else "-j")
    if speed == 300:
        # SSB centred between the two HF tones.
        audio = (x * np.exp(2j * np.pi * 1700 / rate * np.arange(len(x)))).real
    else:
        audio = np.angle(x[1:] * x[:-1].conj())
    output = _offline(audio, rate, [*args, "input.wav"])
    for block in re.split(r"(?m)^DECODED\[\d+\] ", output)[1:]:
        stamp = re.match(r"(\d+):(\d+\.\d+)", block)
        size = re.search(r"length = (\d+)", block)
        if not stamp or not size:
            continue
        delay = 60 * int(stamp[1]) + float(stamp[2])
        raw = bytearray()
        for offset, octets in re.findall(
            r"(?m)^\s*([0-9a-fA-F]{3}):  ((?:[0-9a-fA-F]{2} ){1,16})", block
        ):
            if int(offset, 16) != len(raw):
                break
            raw.extend(bytes.fromhex(octets))
        if len(raw) != int(size[1]) or delay >= len(x) / rate + 0.01:
            continue
        item = fields(bytes(raw), speed)
        if item:
            item.update(
                timing="decoder frame end",
                parties=[
                    {"scheme": "callsign", "role": role, "value": call}
                    for role, call in [
                        ("sender", item["source"]),
                        ("receiver", item["destination"]),
                        *(("relay", call) for call in item["path"]),
                    ]
                ],
                measurements=[_measure("bit_rate", speed, "bit/s")],
            )
            yield min(delay, (len(x) - 1) / rate), "Dire Wolf AX.25 FCS and addresses", item


def _ardop(x, rate):
    # ARDOP uses 1500 Hz as the centre of its audio passband.
    base = signal.resample_poly(x, 12000, rate)
    sound = (base * np.exp(2j * np.pi * 1500 / 12000 * np.arange(len(base)))).real
    output = _offline(
        sound,
        12000,
        ["ardopcf", "--nologfile", "--decodewav", "input.wav", "--hostcommands", "CONSOLELOG 1"],
    )
    by_tick = {}
    blocks = output.split("[DecodeFrame] Frame: ")
    for index, block in enumerate(blocks[1:]):
        # ardopcf reports progress every 100 ms before decoding that block.
        stamps = re.findall(r"(?m)^input\.wav: (\d+\.\d+) sec ", blocks[index])
        delay = min(float(stamps[-1]), (len(x) - 1) / rate) if stamps else 0.0
        header = re.match(
            r"(\S+) Decode PASS,\s+Quality= (\d+),\s+RS fixed (\d+) \(of (\d+) max\)", block
        )
        payload = re.search(
            r"\[RXO ([0-9A-F]{2})\] (\d+) bytes of data as hex values:\s+([0-9A-F ]+)", block
        )
        if not header or not payload or not header[1].endswith((".E", ".O")):
            continue
        try:
            body = bytes.fromhex(payload[3])
        except ValueError:
            continue
        if not body or len(body) != int(payload[2]):
            continue
        item = {
            "type": header[1],
            "frame_hex": body.hex(),
            "layout": "ARDOP data after RS and CRC",
            "session": payload[1],
            "quality": int(header[2]),
            "rs_corrected": int(header[3]),
            "rs_capacity": int(header[4]),
            "timing": "decoder progress (0.1 s)" if stamps else "input interval",
            "frame_index": by_tick.get(delay, 0),
        }
        if body.isascii() and all(c in (9, 10, 13) or 32 <= c < 127 for c in body):
            item["text"] = body.decode("ascii")
        by_tick[delay] = item["frame_index"] + 1
        yield delay, "ARDOP data CRC and RS", item


def _frames(iq, rate, mode):
    # Assign by decoder frame end. Allow for a stuffed 2048-byte packet at
    # 300 bit/s (under 66 s), and a second for decoder flush at the right.
    # ARDOP data bursts fit inside the 20 s history at the other rates.
    history = (70 if mode == "packet-300" else 20) * rate
    step = 60 * rate
    for pos in range(0, len(iq), step):
        left = max(0, pos - history)
        stop = min(len(iq), pos + step)
        x = iq[left : stop + rate]
        if len(x) < rate // 100:
            continue
        rows = _ardop(x, rate) if mode == "ardop" else _direwolf(x, rate, mode)
        for delay, check, data in rows:
            if mode == "ardop" and data["timing"] == "input interval" and len(iq) > step:
                raise ReaderError("ARDOP decoder omitted WAV progress")
            sample = left + round(delay * rate)
            if pos <= sample < stop:
                yield sample / rate, check, data


def _observations(iq, rate, seconds, decode):
    # Text and strips have no frame clock. Retry across a join only when
    # neither adjacent interval reported anything, so we never repeat a hit.
    size = seconds * rate
    previous = False
    for pos in range(0, len(iq), size):
        current = list(decode(iq[pos : pos + size]))
        if pos and not previous and not current:
            left = pos - size // 2
            for delay, check, data in decode(iq[left : left + size]):
                yield left / rate + delay, check, data
        for delay, check, data in current:
            yield pos / rate + delay, check, data
        previous = bool(current)


def read(iq, rate, mode, *, start=None, hz=0, work=None):
    """Read one contiguous moment. Weak-signal slots require UTC and a USB dial frequency."""
    if mode not in MODES or rate < 12000:
        raise ValueError("expected an amateur channel at 12 kHz or more")
    if mode in _TEXT:
        yield from _observations(
            iq, rate, 20 if mode == "cw" else 12, lambda x: _text(x, rate, mode)
        )
    elif mode == "ardop" or mode.startswith("packet-"):
        yield from _frames(iq, rate, mode)
    elif mode in FLDIGI:
        yield from _observations(iq, rate, 60, lambda x: _fldigi(x, rate, mode))
    elif mode == "cw-fm":
        yield from _observations(iq, rate, 20, lambda x: _fm_ident(x, rate))
    elif mode in _WSJT:
        if start is None or start.utcoffset() is None or hz <= 0:
            raise ValueError("expected UTC and dial frequency")
        yield from _wsjt(iq, rate, mode, start, hz)
    else:
        if work is None or work.stat().st_mode & 0o077:
            raise ValueError("expected private picture directory")
        if mode.startswith("datv-"):
            yield from _observations(iq, rate, 2, lambda x: _datv(x, rate, mode, work))
        elif mode == "feldhell":
            yield from _observations(iq, rate, 60, lambda x: _hell(x, rate, work))
        elif mode.startswith("atv-"):
            yield from _atv(iq, rate, mode, work)
        else:
            yield from _pictures(iq, rate, work)


# VIS, image dimensions and line timing from the SSTV Handbook.
_VIS = {
    **amateur.VIS_CODES,
    40: "martin-m2",
    56: "scottie-s2",
    76: "scottie-dx",
    99: "pd-90",
    98: "pd-160",
    96: "pd-180",
    97: "pd-240",
    94: "pd-290",
    55: "wraase-sc2-180",
    63: "wraase-sc2-120",
}
_PD = {
    99: (320, 256, 0.532),
    95: (640, 496, 0.19),
    98: (512, 400, 0.382),
    96: (640, 496, 0.286),
    97: (640, 496, 0.382),
    94: (800, 616, 0.286),
}


def _headers(track):
    # Search the 10 ms break between the two 300 ms leaders at 1 ms resolution.
    means = track[: len(track) // 12 * 12].reshape(-1, 12).mean(axis=1)
    if len(means) < 910:
        return
    possible = np.flatnonzero(
        (abs(means[304:-605] - 1200) < 70)
        & (abs(means[100:-809] - 1900) < 70)
        & (abs(means[500:-409] - 1900) < 70)
    )
    last = -100
    for k in possible:
        if k - last < 50:
            continue
        if (
            np.mean(abs(means[k + 15 : k + 290] - 1900) < 70) < 0.9
            or np.mean(abs(means[k + 320 : k + 600] - 1900) < 70) < 0.9
        ):
            continue
        bits = means[k + 610 : k + 910].reshape(10, 30)[:, 8:22].mean(axis=1)
        if max(abs(bits[[0, 9]] - 1200)) > 50 or np.any(abs(abs(bits[1:9] - 1200) - 100) > 45):
            continue
        ones = bits[1:9] < 1200
        code = int(ones[:7] @ (1 << np.arange(7)))
        if ones.sum() % 2 or code not in _VIS:
            continue
        last = k
        yield int(k), code


def _pixels(track, k, code):
    scottie = code in (60, 56, 76)
    width, height = 320, 256
    sync = 0
    if code in _PD:
        width, height, pixel = _PD[code]
        duration = width * pixel
        period = 22.08 + 4 * duration
        count = height // 2
        pulse = 20
    elif code in (8, 12):
        count = 240
        period = 150 if code == 8 else 300
        pulse = 9
    else:
        count = height
        if code in (55, 63):
            duration = 235 if code == 55 else 156
            pulse = 5.5225
            period = pulse + 0.5 + duration * 3
            offsets = pulse + 0.5 + np.arange(3) * duration
        elif scottie:
            duration = {60: 138.24, 56: 88.064, 76: 345.6}[code]
            period = duration * 3 + 13.5
            pulse = 9
            sync = 2 * (duration + 1.5)
            offsets = [sync + 10.5, 1.5, duration + 3]
        else:
            duration = 146.432 if code == 44 else 73.216
            pulse = 4.862
            period = 3 * duration + pulse + 4 * 0.572
            offsets = [period - duration - 0.572, 5.434, 6.006 + duration]
    rows = (k + 910 + 9 * scottie + period * np.arange(count)) * 12
    # Fit phase to all line sync pulses. The header alone is not a picture.
    span = round(12 * (pulse / 2 + 6))
    phases = np.arange(-span, span + 1)
    centres = np.rint(rows + (sync + pulse / 2) * 12).astype(int)
    if centres[-1] + span >= len(track):
        return None
    levels = track[centres[:, None] + phases]
    good = (abs(levels - 1200) < 90).mean(axis=0) > 0.85
    if good.sum() < 24:
        return None
    correction = np.median(phases[good])

    def scan(offset, length):
        at = rows[:, None] + correction + 12 * (offset + length * (np.arange(width) + 0.5) / width)
        index = np.rint(at).astype(int)
        return (track[index] - 1500) * (255 / 800)

    if rows[-1] + correction + period * 12 > len(track) + 2:
        return None
    if code in _PD:
        y0, cr, cb, y1 = [scan(22.08 + i * duration, duration) for i in range(4)]
        y = np.stack((y0, y1), axis=1).reshape(height, width)
        cr, cb = cr.repeat(2, axis=0), cb.repeat(2, axis=0)
    elif code == 8:
        y = scan(12, 88)
        colour = scan(106, 44)
        cr, cb = colour[::2].repeat(2, axis=0), colour[1::2].repeat(2, axis=0)
    elif code == 12:
        y, cr, cb = scan(12, 138), scan(156, 69), scan(231, 69)
    else:
        rgb = np.stack([scan(off, duration) for off in offsets], axis=-1)
        return np.clip(rgb, 0, 255).astype("u1")
    cb, cr = cb - 128, cr - 128
    rgb = np.stack((y + 1.402 * cr, y - 0.344136 * cb - 0.714136 * cr, y + 1.772 * cb), axis=-1)
    return np.clip(rgb, 0, 255).astype("u1")


def _pictures(iq, rate, work):
    for pos in range(0, len(iq), 120 * rate):
        x = iq[pos : pos + (120 + SSTV_LOOKAHEAD_S) * rate]
        if len(x) < 36 * rate:
            break
        for modulation in ("usb", "lsb", "fm"):
            if modulation == "fm":
                audio = np.angle(x[1:] * x[:-1].conj())
                base = signal.hilbert(signal.resample_poly(audio, 12000, rate))
            elif modulation == "usb":
                base = signal.resample_poly(x, 12000, rate)
            else:
                base = base.conj()
            track = np.angle(base[1:] * base[:-1].conj()) * (12000 / (2 * np.pi))
            for k, code in _headers(track):
                if k >= 120000:
                    break
                pixels = _pixels(track, k, code)
                if pixels is None:
                    continue
                yield (
                    pos / rate + k / 1000,
                    None,
                    {
                        "type": "sstv",
                        "variant": _VIS[code],
                        "vis": code,
                        "modulation": modulation,
                        "certainty": "measured",
                        **_save_picture(work, pixels),
                        "sync": "VIS parity and line timing",
                    },
                )


def _save_picture(work, pixels):
    height, width = pixels.shape[:2]
    blob = f"P6\n{width} {height}\n255\n".encode() + pixels.tobytes()
    digest = hashlib.sha256(blob).hexdigest()
    name = digest + ".ppm"
    target = work / name
    # Publish a complete inode without replacing an existing file or symlink.
    with tempfile.NamedTemporaryFile(dir=work) as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(blob)
        file.flush()
        try:
            os.link(file.name, target)
        except FileExistsError:
            if target.is_symlink() or not target.is_file() or target.read_bytes() != blob:
                raise ValueError("conflicting picture") from None
    return {"file": name, "sha256": digest, "width_px": width, "height_px": height}


def _hell(iq, rate, work):
    # Feld Hell transmits seven rows bottom first, 17.5 columns per second.
    # Duplicate the strip vertically so an unknown column phase stays readable.
    for pos in range(0, len(iq), 60 * rate):
        x = iq[pos : pos + 60 * rate]
        if len(x) < 3 * rate:
            continue
        y = signal.resample_poly(x, 1960, rate)
        envelope = abs(y)
        low, high = np.percentile(envelope, [10, 95])
        if high < max(1e-8, low * 3):
            continue
        edges = np.flatnonzero(np.diff(envelope > (low + high) / 2))
        if len(edges) < 30:
            continue
        # The shortest ink runs may be half a dot. Require a stable transition clock.
        clock = np.exp(2j * np.pi * edges / 8).mean()
        if abs(clock) < 0.7:
            continue
        origin = round(np.angle(clock) * 8 / (2 * np.pi)) % 8
        width = (len(y) - origin) // 112
        level = envelope[origin : origin + width * 112].reshape(width, 14, 8).mean(axis=2)
        strip = np.clip(255 * (high - level) / (high - low), 0, 255).astype("u1").T[::-1]
        rgb = np.tile(strip, (2, 1))[:, :, None].repeat(3, axis=2)
        yield (
            pos / rate,
            None,
            {
                "type": "feldhell",
                "certainty": "measured",
                "modulation": "OOK",
                "clock_coherence": float(abs(clock)),
                "measurements": [_measure("dot_rate", 122.5, "baud")],
                **_save_picture(work, rgb),
            },
        )


def _atv(iq, rate, mode, work):
    # ITU-R BT.470, 625-line negative modulation. Keep the monochrome field
    # preview separate from the untouched recording. Never infer a station.
    if rate != 8000000:
        raise ValueError("625-line television needs an 8 MHz channel")
    for pos in range(0, len(iq), rate):
        x = iq[pos : pos + rate // 16]
        if len(x) < rate // 25:
            break
        level = abs(x) if mode.endswith("am") else -np.angle(x[1:] * x[:-1].conj())
        low, black, peak = np.percentile(level, [1, 80, 99])
        if peak - black < 0.12 * (peak - low) or peak <= low:
            continue
        edges = np.flatnonzero(np.diff(np.r_[False, level > (peak + black) / 2, False])).reshape(
            -1, 2
        )
        lengths = edges[:, 1] - edges[:, 0]
        # Broad vertical pulses occur half a line apart. Short line pulses
        # follow the equalising interval. Reject a line comb alone.
        broad = edges[(lengths >= 200) & (lengths <= 235), 0]
        short = edges[(lengths >= 32) & (lengths <= 43), 0]
        if len(broad) < 5 or len(short) < 288:
            continue
        for start in broad[:-4]:
            if not all(np.min(abs(broad - start - j * 256)) <= 3 for j in range(1, 5)):
                continue
            at = np.searchsorted(short, start + 5 * 256)
            if at >= len(short):
                continue
            lines = short[at] + 512 * np.arange(300)
            if lines[-1] + 512 > len(level):
                break
            inside = np.searchsorted(short, lines - 3)
            if np.mean(abs(short[np.minimum(inside, len(short) - 1)] - lines) < 4) < 0.93:
                continue
            active = level[lines[12:, None] + np.arange(84, 500)]
            image = np.clip((black - active) * 255 / (black - low), 0, 255).astype("u1")
            yield (
                (pos + int(start)) / rate,
                None,
                {
                    "type": mode,
                    "certainty": "measured",
                    "modulation": mode[-2:].upper(),
                    "sync": "625-line horizontal and vertical",
                    "variant": "monochrome field preview",
                    "measurements": [_measure("line_rate", 15625, "Hz")],
                    **_save_picture(work, image[:, :, None].repeat(3, axis=2)),
                },
            )
            break


def _psi(stream, pid, table):
    # ISO/IEC 13818-1. Only complete current sections within one TS packet.
    for pos in range(0, len(stream) - 187, 188):
        packet = stream[pos : pos + 188]
        if packet[0] != 0x47 or int.from_bytes(packet[1:3], "big") & 0xDFFF != 0x4000 | pid:
            continue
        if packet[3] & 0xD0 != 0x10:
            continue
        i = 5 + packet[4] if packet[3] & 32 else 4
        if i >= 188:
            continue
        section = packet[i + 1 + packet[i] :]
        if len(section) < 12 or section[0] != table or section[1] & 0xF0 != 0xB0:
            continue
        size = 3 + (int.from_bytes(section[1:3], "big") & 4095)
        if not 12 <= size <= len(section) or not section[5] & 1 or section[6:8] != b"\0\0":
            continue
        section = section[:size]
        crc = 0xFFFFFFFF
        for byte in section:
            crc ^= byte << 24
            for _ in range(8):
                crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
        if not crc:
            return section
    return None


def _programme(stream):
    pat = _psi(stream, 0, 0)
    if not pat or len(pat) % 4:
        return None
    for pos in range(8, len(pat) - 4, 4):
        number = int.from_bytes(pat[pos : pos + 2], "big")
        pid = int.from_bytes(pat[pos + 2 : pos + 4], "big") & 8191
        if not number or not 16 <= pid < 8191:
            continue
        pmt = _psi(stream, pid, 2)
        if not pmt or len(pmt) < 21 or int.from_bytes(pmt[3:5], "big") != number:
            continue
        i = 12 + (int.from_bytes(pmt[10:12], "big") & 4095)
        tracks = []
        while i + 5 <= len(pmt) - 4:
            tracks.append(
                {"stream_type": pmt[i], "pid": int.from_bytes(pmt[i + 1 : i + 3], "big") & 8191}
            )
            i += 5 + (int.from_bytes(pmt[i + 3 : i + 5], "big") & 4095)
        if tracks and i == len(pmt) - 4:
            return {
                "frame_hex": (pat + pmt).hex(),
                "layout": "MPEG-TS PAT then PMT with CRC",
                "transport_stream_id": int.from_bytes(pat[3:5], "big"),
                "program_number": number,
                "pmt_pid": pid,
                "pcr_pid": int.from_bytes(pmt[8:10], "big") & 8191,
                "tracks": tracks,
            }
    return None


def _datv(iq, rate, mode, work):
    symbols = int(mode.split("-")[-1]) * 1000
    args = ["leandvb", "--f32", "-f", str(rate), "--sr", str(symbols), "--cr", "1/2"]
    for pos in range(0, len(iq), 2 * rate):
        x = iq[pos : pos + 2 * rate]
        if len(x) < rate // 10:
            break
        try:
            stream = subprocess.run(
                args,
                input=x.astype("=c8", copy=False).tobytes(),
                capture_output=True,
                timeout=30,
                check=True,
            ).stdout
        except OSError, subprocess.SubprocessError:
            raise ReaderError("LeanDVB failed") from None
        item = _programme(stream)
        if not item:
            continue
        # A checked table does not certify the video. A stream may be audio only.
        video = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-threads",
            "1",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-map",
            f"0:p:{item['program_number']}:v:0",
            "-an",
            "-frames:v",
            "1",
            "-vf",
            "scale=320:240",
            "-threads",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        try:
            image = subprocess.run(
                video, input=stream, capture_output=True, timeout=10, check=True
            ).stdout
        except OSError, subprocess.SubprocessError:
            item["preview_error"] = "FFmpeg could not extract video"
            image = b""
        if len(image) == 320 * 240 * 3:
            item.update(_save_picture(work, np.frombuffer(image, dtype="u1").reshape(240, 320, 3)))
            item["preview"] = "unchecked first video frame"
        yield (
            pos / rate,
            "MPEG-TS PAT and PMT CRC-32",
            {
                "type": mode,
                "timing": "input interval",
                "code_rate": "1/2",
                "measurements": [_measure("symbol_rate", symbols, "Bd")],
                **item,
            },
        )
