"""Make optional listening copies without changing the inputs to transcription."""

import argparse
import hashlib
import json
import os
import sqlite3
import stat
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


def shared_snapshot(db: sqlite3.Connection) -> bool:
    """Recognise both shared publisher formats, including already published snapshots."""
    # Only the shared publisher adds this legacy column. Its value is no longer used.
    return bool(
        db.execute("""SELECT 1 FROM pragma_table_info('calls') WHERE name='cleaned'
            AND EXISTS (SELECT 1 FROM sqlite_schema WHERE type='table' AND name='feed')""").fetchone()
    )


def private_copies(directory: Path, root: Path) -> Path:
    """Require an existing user-only directory separate from the sealed result root."""
    info = directory.lstat()
    resolved = directory.resolve(strict=True)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or resolved.is_relative_to(root)
        or root.is_relative_to(resolved)
    ):
        raise ValueError(
            "choose a separate private listening-copy directory outside shared results"
        )
    return resolved


def shared_original(name: str, root: Path) -> Path | None:
    """Resolve only a regular original on the published mount, never a link."""
    path = Path(name)
    if path.suffix != ".mp3" or not path.is_relative_to(root):
        return None
    try:
        if path.resolve(strict=True) == path and path.is_file():
            return path
    except OSError:
        pass
    return None


def _copy_path(original: Path, copies: Path) -> Path:
    # Includes the mount and accepted layer path, not the bare MP3 name or the
    # event key (which can survive a change in the winning reader).
    key = hashlib.sha256(os.fsencode(original)).hexdigest()
    return copies / (key + ".mp3")


def listening_copy(original: Path, copies: Path) -> Path | None:
    """Find the current private copy of a validated shared original, if present."""
    path = _copy_path(original, copies)
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
        return path
    return None


def _shared_inputs(database: Path, root: Path, copies: Path) -> list[tuple[str, str]]:
    from airsweeper import listen_store
    from airsweeper.listen.analogue import PROFILES

    if not database.is_file():
        raise FileNotFoundError("shared browser snapshot unavailable")
    if database.resolve().is_relative_to(root):
        raise ValueError("keep the browser snapshot outside shared results")
    modes = PROFILES.keys() - {"broadcast-fm"}
    with closing(
        listen_store._open(database, read_only=True, allow_feed=True, immutable=True)
    ) as db:
        if not shared_snapshot(db):
            raise ValueError("expected a published shared browser snapshot")
        rows = db.execute(
            "SELECT DISTINCT protocol,mp3 FROM calls WHERE status='audio' AND NOT encrypted AND mp3 IS NOT NULL"
        )
        originals = dict.fromkeys(name for mode, name in rows if mode in modes)
    pairs = []
    for name in originals:
        path = shared_original(name, root)
        if path is None or path.name.endswith(".listening.mp3"):
            continue
        if listening_copy(path, copies) is None:
            pairs.append((str(path), str(_copy_path(path, copies))))
    return pairs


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
    source.add_argument("--shared", type=Path, help="published shared browser snapshot")
    parser.add_argument("--results", type=Path, help="shared result root, for --shared only")
    parser.add_argument(
        "--copies", type=Path, help="private listening-copy directory, for --shared only"
    )
    args = parser.parse_args(argv)
    shared_paths = (args.shared, args.results, args.copies)
    if any(shared_paths) and not all(shared_paths):
        parser.error("use --shared, --results and --copies together")
    try:
        _model(args.model, args.fetch)
        if args.fetch:
            return 0
        if args.shared:
            root = args.results.resolve(strict=True)
            if not root.is_dir():
                raise ValueError("expected a shared result directory")
            paths = _shared_inputs(args.shared, root, private_copies(args.copies, root))
        else:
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
def _copy(path: Path, model: Path, sf, dpdfnet, output: Path | None = None) -> None:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        samples, rate = sf.read(stream, dtype="float32")
    if samples.ndim != 1 or not len(samples):
        raise ValueError("expected mono audio")
    audio = dpdfnet.enhance(samples, rate, model="dpdfnet2_8khz", onnx_path=model, attn_limit_db=12)
    target = output if output is not None else path.with_suffix(".listening.mp3")
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".mp3") as tmp:
        sf.write(tmp.name, audio, rate, bitrate_mode="CONSTANT", compression_level=0.5)
        os.link(tmp.name, target)


def _batch(model: Path, paths: list[str | tuple[str, str]]) -> int:
    try:
        sf = import_module("soundfile")
        dpdfnet = import_module("dpdfnet")
    except ImportError:
        print("Use --python with dpdfnet and soundfile installed", file=sys.stderr)
        return 1
    failed = 0
    for item in paths:
        try:
            if isinstance(item, str):
                _copy(Path(item), model, sf, dpdfnet)
            else:
                source, target = item
                _copy(Path(source), model, sf, dpdfnet, Path(target))
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Could not make listening copy ({type(error).__name__})", file=sys.stderr)
            failed += 1
    print(f"Listening copies made {len(paths) - failed}, failed {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(_batch(Path(sys.argv[1]), json.load(sys.stdin)))
