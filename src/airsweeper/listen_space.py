"""Offline open signalling. Keep external tools separate and discard their logs."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from scipy.signal import resample_poly

from airsweeper.diagnostics import run_program
from airsweeper.listen_readers import ReaderError

NAME = "listen_space"
VERSION = 3
MODES = ("orbcomm", "inmarsat-c", "iridium", "sat-telemetry", "lrpt", "hrpt")


def _run(args, work, data=None, *, restarted=False):
    env = dict(os.environ, GR_SATELLITES_SUBMIT_TLM="no")
    try:
        done = run_program(
            args,
            cwd=work,
            input=data,
            capture_output=True,
            timeout=150,
            env=env,
            check=True,
            restarted=restarted,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReaderError("satellite decoder failed") from exc
    if b"Error running command" in done.stdout + done.stderr:
        raise ReaderError("satellite decoder rejected input")
    return done.stdout


def _checked(packet):
    total = acc = 0
    for byte in packet:
        total += byte
        acc += total
    return (total | acc) & 255 == 0


def signalling(data, mode):
    """ORBCOMM STX system packets and Inmarsat-C bulletin boards only."""
    size = 600 if mode == "orbcomm" else 640
    for start in range(0, len(data) - size + 1, size):
        frame = data[start : start + size]
        if mode == "orbcomm":
            at = 0
            while at < len(frame):
                kind = frame[at]
                length = 24 if kind == 0x65 else 12
                packet = frame[at : at + length]
                if kind in (0x65, 0x1C) and len(packet) == length and _checked(packet):
                    fields = {
                        "type": mode,
                        "variant": "sync" if kind == 0x65 else "channel list",
                        "frame_hex": packet.hex(),
                    }
                    if kind == 0x65:
                        slot = packet[5]
                        fields["channel_hz"] = 137000000 + 2500 * (
                            slot + 256 if slot <= 64 else slot
                        )
                    else:
                        fields["list_index"] = packet[1] & 15
                        fields["channels"] = [
                            (int.from_bytes(packet[2:10], "little") >> shift) & 4095
                            for shift in range(48, -1, -12)
                        ]
                    yield fields
                at += length
        else:
            n = (frame[0] & 15) + 1
            packet = frame[:n]
            number = int.from_bytes(packet[2:4], "big")
            if (
                frame[0] >> 4 == 7
                and n >= 14
                and packet[-2:] != bytes(2)
                and _checked(packet)
                and number < 10000
            ):
                yield {
                    "type": mode,
                    "variant": "bulletin",
                    "network_version": packet[1],
                    "frame": number,
                    "signalling_channels": packet[4] >> 2,
                    "satellite": packet[7] >> 6,
                    "station": packet[7] & 63,
                    "services": int.from_bytes(packet[9:11], "big"),
                    "frame_hex": packet.hex(),
                }


def _one(work, suffix):
    paths = list(work.glob("*" + suffix))
    if len(paths) != 1:
        raise ReaderError("expected one satellite output")
    return paths[0]


def read(iq, rate, mode, *, centre=1624500000, norad=None):
    from airsweeper import listen_itl

    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = work / "input.c64"
        simplex = mode == "iridium" and centre >= 1626000000
        if simplex:
            iq = listen_itl.baseband(iq, rate)
            rate = 1000000
            centre -= 100000
        elif mode == "iridium" and rate % 500000:
            from math import gcd

            factor = gcd(rate, 1000000)
            iq = resample_poly(iq, 1000000 // factor, rate // factor)
            rate = 1000000
        iq.astype("<c8", copy=False).tofile(source)
        if mode == "iridium":
            bursts = _run(
                [
                    "iridium-extractor",
                    "--offline",
                    *(["-b", "16", "-w", "38000", "-d", "9"] if simplex else []),
                    "-f",
                    "cf32_le",
                    "-r",
                    str(rate),
                    "-c",
                    str(centre),
                    str(source),
                ],
                work,
            )
            parser = os.getenv("IRIDIUM_PARSER", "/usr/src/iridium-toolkit/iridium-parser.py")
            if simplex:
                yield from listen_itl.frames(bursts, parser, work, _run)
                return
            rows = _run(
                [parser, "-e", "-p", "--filter", "IridiumBCMessage", "-o", "json"], work, bursts
            )
            for line in rows.splitlines():
                item = json.loads(line)
                if item.get("type") == "IridiumBCMessage" and "sv_id" in item and "beam_id" in item:
                    fields = {
                        k: item[k]
                        for k in (
                            "sv_id",
                            "beam_id",
                            "slot",
                            "iri_time",
                            "sv_blocking",
                            "acqu_subband",
                            "acqu_channels",
                        )
                        if k in item
                    }
                    yield (
                        float(item["timestamp"]) / 1000,
                        "IBC BCH and parity",
                        dict(fields, type=mode, variant="IBC"),
                    )
            return
        if mode == "sat-telemetry":
            number = str(norad) if norad is not None else os.environ.get("SATELLITE_NORAD", "")
            if not number.isdecimal():
                raise ReaderError("select a SatYAML transmitter with SATELLITE_NORAD")
            # KISS strips the checksum and mixes transmitters. Only attribute frames
            # when every transmitter in this definition has the same checked framing.
            profile = json.loads(
                _run(
                    [
                        os.environ.get("SATELLITES_PYTHON", "/usr/bin/python3"),
                        "-c",
                        (
                            "import sys,json; from satellites.satyaml import yamlfiles; "
                            "y=yamlfiles.open_satyaml(norad=int(sys.argv[1])); "
                            "print(json.dumps([[x['framing'],x['baudrate']] for x in y['transmitters'].values()]))"
                        ),
                        number,
                    ],
                    work,
                )
            )
            target = work / "result.kiss"
            args = [
                "gr_satellites",
                number,
                "--rawfile",
                str(source),
                "--iq",
                "--samp_rate",
                str(rate),
                "--kiss_out",
                str(target),
                "--dump_path",
                tmp,
            ]
            _run(args, work)
            # Preserve the normal wide-deviation run. A narrow 1200 baud
            # transmitter can be lost to noise in the default 5 kHz filter.
            if (
                {tx[0] for tx in profile} == {"USP"}
                and any(tx[1] == 1200 for tx in profile)
                and not target.stat().st_size
            ):
                _run([*args, "--deviation", "300", "--use_agc"], work)
            for frame in target.read_bytes().split(b"\xc0")[1:-1]:
                if frame[:1] != b"\x00" or len(frame) < 2:
                    continue
                raw = frame[1:].replace(b"\xdb\xdc", b"\xc0").replace(b"\xdb\xdd", b"\xdb")
                check, fields = telemetry(raw, profile)
                yield (
                    0.0,
                    check,
                    dict(fields, norad=int(number), timing="window", time_window_s=len(iq) / rate),
                )
            return
        params = ["--samplerate", str(rate), "--baseband_format", "cf32"]
        if mode in ("lrpt", "hrpt"):
            yield from pictures(work, source, mode, params, len(iq) / rate)
            return
        if mode == "orbcomm":
            # Replay the closed input once after a timeout. A killed pipeline
            # can leave a partial frame file, so never reuse its output folder.
            for retry in (False, True):
                work = Path(tmp) / ("retry" if retry else "first")
                work.mkdir()
                try:
                    _run(
                        [
                            "satdump",
                            "pipeline",
                            "orbcomm_stx",
                            "baseband",
                            str(source),
                            str(work),
                            *params,
                        ],
                        work,
                        restarted=retry,
                    )
                    break
                except ReaderError as exc:
                    if retry or not isinstance(exc.__cause__, subprocess.TimeoutExpired):
                        raise
        elif mode == "inmarsat-c":
            _run(
                [
                    "satdump",
                    "module",
                    "psk_demod",
                    str(source),
                    "signal",
                    f"--samplerate={rate}",
                    "--baseband_format=cf32",
                    "--symbolrate=1200",
                    "--rrc_alpha=0.6",
                    "--constellation=bpsk",
                    "--pll_bw=0.03",
                ],
                work,
            )
            _run(
                ["satdump", "module", "inmarsat_stdc_decoder", str(_one(work, ".soft")), "frames"],
                work,
            )
        else:
            raise ValueError("unknown satellite mode")
        for item in signalling(_one(work, ".frm").read_bytes(), mode):
            yield 0.0, "Fletcher-16", dict(item, timing="window", time_window_s=len(iq) / rate)


def telemetry(raw, profile):
    """Only known checksum-enforcing gr-satellites deframers may emit private bytes."""
    from airsweeper.listen_packet import fields

    kinds = {tx[0] for tx in profile}
    speeds = {tx[1] for tx in profile}
    if kinds == {"GEOSCAN"}:
        return "GEOSCAN CRC16", {"type": "geoscan", "frame_hex": raw.hex(), "octets": len(raw)}
    if kinds == {"USP"} or (kinds and kinds <= {"AX.25", "AX.25 G3RUH"}):
        packet = fields(raw, profile[0][1])
        if packet:
            if len(speeds) > 1:
                packet.pop("speed", None)
            # USP uses the gr-satellites Reed-Solomon decoder before
            # extracting the AX.25 payload. There is no independent FCS here.
            check = "AX.25 FCS"
            if kinds == {"USP"}:
                check = "USP Reed-Solomon"
                packet.update(framing="USP", layout="AX.25 inside a USP frame")
            return check, {k: v for k, v in packet.items() if v is not None}
    return None, {"type": "sat-telemetry", "certainty": "measured", "octets": len(raw)}


def checked_run(path):
    """CCSDS 131.0-B conventional basis, four interleaved RS(255,223) words."""
    import numpy as np

    from airsweeper.detectors.reed_solomon import ReedSolomon

    field = ReedSolomon(0x187, 0)
    powers = np.asarray([*field.exp[:255], 0], dtype=np.uint8)
    logs = np.asarray(field.log)
    roots = 11 * np.arange(112, 144)[:, None, None] * np.arange(254, -1, -1)[None, :, None]
    indices = (roots + logs) % 255
    indices[:, :, 0] = 255
    lookup = powers[indices]
    positions = np.arange(255)
    best = run = 0
    with path.open("rb") as stream:
        while frame := stream.read(1024):
            if (
                len(frame) != 1024
                or not frame.startswith(bytes.fromhex("1acffc1d"))
                or not any(frame[4:896])
            ):
                run = 0
                continue
            words = np.frombuffer(frame, dtype=np.uint8, offset=4).reshape(255, 4).T
            syndromes = np.bitwise_xor.reduce(lookup[:, positions, words], axis=-1)
            run = 0 if syndromes.any() else run + 1
            best = max(best, run)
    return best


def image_size(image):
    from PIL import Image

    try:
        with image.open("rb") as stream:
            stream.seek(-12, os.SEEK_END)
            if stream.read() != bytes.fromhex("0000000049454e44ae426082"):
                return None
        with Image.open(image, formats=("PNG",)) as picture:
            picture.verify()
        with Image.open(image, formats=("PNG",)) as picture:
            picture.load()
            return picture.size
    except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
        return None


def pictures(work, source, mode, params, duration):
    """Require a run of transfer frames and an actual image from the same private job."""
    import hashlib
    import shutil

    families = {
        "lrpt": ("meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"),
        "hrpt": ("meteor_hrpt", "metop_ahrpt", "fengyun3_ab_ahrpt", "fengyun3_c_ahrpt"),
    }
    pipeline = os.getenv("SATDUMP_WEATHER", families[mode][0])
    if pipeline not in families[mode]:
        raise ReaderError("select a compatible weather pipeline")
    folder = os.getenv("SATDUMP_PICTURES")
    if not folder or not Path(folder).is_dir() or Path(folder).stat().st_mode & 0o077:
        raise ReaderError("set SATDUMP_PICTURES to a private output directory")
    _run(["satdump", "pipeline", pipeline, "baseband", str(source), str(work), *params], work)
    count = max(
        (checked_run(path) for path in work.glob("*.cadu") if not path.is_symlink()), default=0
    )
    for image in work.rglob("*.png"):
        if image.is_symlink() or not image.is_file():
            continue
        size = image_size(image)
        if not size:
            continue
        if count < 3:
            yield (
                0.0,
                None,
                {
                    "type": mode,
                    "variant": pipeline,
                    "certainty": "measured",
                    "frames_in_run": count,
                    "timing": "window",
                    "time_window_s": duration,
                },
            )
            return
        with image.open("rb") as stream:
            name = hashlib.file_digest(stream, "sha256").hexdigest() + ".png"
        with TemporaryDirectory(dir=folder) as staging:
            copy = Path(staging) / name
            shutil.copyfile(image, copy)
            copy.chmod(0o600)
            copy.replace(Path(folder) / name)
        yield (
            0.0,
            "CCSDS Reed-Solomon (255,223)",
            {
                "type": mode,
                "variant": pipeline,
                "image": name,
                "frames_in_run": count,
                "width": size[0],
                "height": size[1],
                "timing": "window",
                "time_window_s": duration,
            },
        )
