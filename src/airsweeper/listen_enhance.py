"""Make optional listening copies without changing the inputs to transcription."""

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import closing
from importlib import import_module
from pathlib import Path

URL = (
    "https://huggingface.co/Ceva-IP/DPDFNet/resolve/"
    "dd6818d00f50c836fed43a6243ebe49116de5964/onnx/dpdfnet2_8khz.onnx"
)
SHA256 = "6218f1dbd6e4bac5768c63b7d899fe7b84b3788f2a35c4e246d4ab0946165c5d"
SIZE = 10_188_357


def _verify(data: bytes) -> None:
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("DPDFNet2 model failed SHA-256 verification")


def _model(path: Path, fetch: bool) -> None:
    if fetch:
        print(
            "Ceva DPDFNet2, Apache 2.0 (https://www.apache.org/licenses/LICENSE-2.0)",
            URL,
            flush=True,
        )
    if path.exists() or not fetch:
        with path.open("rb") as stream:
            _verify(stream.read(SIZE + 1))
        return
    with urllib.request.urlopen(URL, timeout=60) as response:
        data = response.read(SIZE + 1)
    _verify(data)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, path)


def _inputs(folder: Path | None, database: Path | None) -> list[str]:
    from airsweeper import listen_store
    from airsweeper.listen.analogue import PROFILES

    modes = PROFILES.keys() - {"broadcast-fm"}
    if database:
        with closing(listen_store._open(database, read_only=True)) as db:
            rows = db.execute(
                "SELECT protocol,mp3 FROM calls WHERE status='audio' AND encrypted=0 AND mp3 IS NOT NULL"
            )
            paths = [Path(name) for mode, name in rows if mode in modes]
    else:
        assert folder is not None
        paths = []
        for _, row in listen_store.reports(folder, data=False):
            name = row.get("file")
            if (
                row.get("mode") in modes
                and row.get("status") == "audio"
                and str(row.get("encrypted")).lower() in ("none", "", "false", "0")
                and name
                and Path(name).name == name
            ):
                paths.append(folder / name)
    return [
        str(p)
        for p in dict.fromkeys(paths)
        if p.suffix == ".mp3"
        and not p.name.endswith(".listening.mp3")
        and not p.is_symlink()
        and not p.with_suffix(".listening.mp3").exists()
    ]


def command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="airsweeper listen enhance")
    parser.add_argument("--model", type=Path, required=True, help="local DPDFNet2 8 kHz ONNX file")
    parser.add_argument(
        "--python", default=sys.executable, help="Python with dpdfnet and soundfile"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fetch", action="store_true", help="download and verify the model only")
    source.add_argument("--database", type=Path, help="private listen database")
    source.add_argument("--out", type=Path, help="listen export with a calls report")
    args = parser.parse_args(argv)
    try:
        _model(args.model, args.fetch)
        if args.fetch:
            return 0
        paths = _inputs(args.out, args.database)
        if not paths:
            print("No new analogue MP3s")
            return 0
        return subprocess.run(
            [args.python, "-I", __file__, args.model], check=False, input=json.dumps(paths).encode()
        ).returncode
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"listen enhance: {error}", file=sys.stderr)
        return 1


# Run once per batch in the optional model environment, independent of airsweeper.
def _copy(path: Path, model: Path, sf, dpdfnet) -> None:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        samples, rate = sf.read(stream, dtype="float32")
    if samples.ndim != 1 or not len(samples):
        raise ValueError("expected mono audio")
    audio = dpdfnet.enhance(samples, rate, model="dpdfnet2_8khz", onnx_path=model, attn_limit_db=12)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".mp3") as tmp:
        sf.write(tmp.name, audio, rate, bitrate_mode="CONSTANT", compression_level=0.5)
        os.link(tmp.name, path.with_suffix(".listening.mp3"))


def _batch(model: Path, paths: list[str]) -> int:
    try:
        sf = import_module("soundfile")
        dpdfnet = import_module("dpdfnet")
    except ImportError:
        print("Use --python with dpdfnet and soundfile installed", file=sys.stderr)
        return 1
    failed = 0
    for name in paths:
        try:
            _copy(Path(name), model, sf, dpdfnet)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Could not make listening copy ({type(error).__name__})", file=sys.stderr)
            failed += 1
    print(f"Listening copies made {len(paths) - failed}, failed {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(_batch(Path(sys.argv[1]), json.load(sys.stdin)))
