"""Local transcription of clear offline calls. Automatic alternatives are private search aids."""

import argparse
import fcntl
import hashlib
import json
import math
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import tomllib
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import partial
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

from airsweeper import diagnostics, listen_store, telemetry
from airsweeper.detectors.analogue import AUDIO_HZ, speech
from airsweeper.listen_automatic import Airband, Automatic, process
from airsweeper.listen_cohere import Cohere
from airsweeper.listen_parakeet import Parakeet
from airsweeper.listen_speakers import Speakers

VERSION = "1"
MAX_ATTEMPTS = 3


class EmptyAudio(ValueError):
    """The decoder produced no PCM samples."""


class RequestFailure(HTTPException):
    """Only a numeric HTTP status, never the server's response body."""


@dataclass(frozen=True)
class Settings:
    endpoint: str
    model: str
    version: str
    verifier: str
    verifier_version: str

    def __post_init__(self):
        if not all(isinstance(s, str) and s.strip() for s in vars(self).values()):
            raise ValueError
        if self.model == self.verifier:
            raise ValueError
        validate_endpoint(self.endpoint)


def validate_endpoint(endpoint):
    """Require a numeric loopback HTTP server with a port and path."""
    if not isinstance(endpoint, str):
        raise TypeError
    url = urlsplit(endpoint)
    if (
        url.scheme != "http"
        or url.hostname not in ("127.0.0.1", "::1")
        or url.username is not None
        or url.query
        or url.fragment
        or not url.path
        or not url.port
    ):
        raise ValueError


def _request(endpoint: str, model: str, mp3: bytes) -> dict:
    # A direct connection ignores environment proxies and never follows redirects.
    url = urlsplit(endpoint)
    boundary = secrets.token_hex(24)
    body = b""
    for key, value in (("model", model), ("response_format", "verbose_json"), ("temperature", "0")):
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
    body += (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="call.mp3"\r\n'
            "Content-Type: audio/mpeg\r\n\r\n"
        ).encode()
        + mp3
        + f"\r\n--{boundary}--\r\n".encode()
    )
    client = HTTPConnection(url.hostname or "", url.port, timeout=60)
    try:
        client.request(
            "POST", url.path, body, {"Content-Type": "multipart/form-data; boundary=" + boundary}
        )
        response = client.getresponse()
        if response.status != 200:
            if response.status in (401, 403, 404, 405) or 300 <= response.status < 400:
                raise RuntimeError("speech service configuration")
            try:
                error = json.loads(response.read(65536))
            except ValueError:
                error = None
            if isinstance(error, dict) and isinstance(error.get("error"), dict):
                detail = error["error"]
                if detail.get("param") == "model" or detail.get("code") in (
                    "model_not_found",
                    "invalid_model",
                    "model_not_loaded",
                ):
                    raise RuntimeError("speech model unavailable")
            raise RequestFailure(response.status)
        return json.loads(response.read())
    finally:
        client.close()


def _pcm(mp3: bytes, rate: int = AUDIO_HZ) -> np.ndarray:
    raw = diagnostics.run_program(
        [
            "ffmpeg",
            "-nostdin",
            "-threads",
            "1",
            "-f",
            "mp3",
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-f",
            "s16le",
            "pipe:1",
        ],
        input=mp3,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=60,
    ).stdout
    if not raw:
        raise EmptyAudio
    return np.frombuffer(raw, "<i2").astype(float) / 32768


def _heard(audio: np.ndarray) -> bool:
    if np.max(np.abs(audio), initial=0) <= 0.001 or not speech(audio, "flat").margin_db > 0:
        return False
    # MP3 coding can give stationary noise a rhythm after spectral subtraction.
    # Require 4 dB of variation in the original 32 ms frames as well.
    frames = audio[: len(audio) // 256 * 256].reshape(-1, 256)
    power = np.mean(frames**2, axis=1)
    active = power[power > power.max() * 0.001]
    if len(active) < 12:
        return False
    low, high = np.percentile(active, [10, 90])
    return bool(high > low * 10**0.4)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _plausible(text, start, end, audio):
    words = _words(text)
    return not (
        not words
        or " ".join(words)
        in {
            "thank you",
            "thanks",
            "thanks for watching",
            "thank you for watching",
            "goodbye",
            "bye",
        }
        or len(words) > 6 * (end - start) + 1
        or len(set(words)) * 2 < len(words)
        or not _heard(audio[int(start * AUDIO_HZ) : int(end * AUDIO_HZ)])
    )


def _candidate(result: dict, audio: np.ndarray) -> tuple[str, list[dict], float] | None:
    if not isinstance(result, dict):
        raise TypeError
    segments = result["segments"]
    if not isinstance(segments, list):
        raise TypeError
    kept = []
    trust = 1.0
    previous = 0.0
    for segment in segments:
        if not isinstance(segment, dict):
            raise TypeError
        start, end = float(segment["start"]), float(segment["end"])
        text = segment["text"]
        if not isinstance(text, str) or not previous <= start < end <= len(audio) / AUDIO_HZ + 0.5:
            return None
        previous = end
        # Some servers omit confidence fields. Never infer a high score from missing evidence.
        logp = float(segment.get("avg_logprob", -100))
        quiet = float(segment.get("no_speech_prob", 1))
        if not (-0.5 <= logp <= 0 and 0 <= quiet <= 0.2):
            return None
        if not _plausible(text, start, end, audio):
            return None
        trust = min(trust, math.exp(logp), 1 - quiet)
        kept.append({"start": start, "end": end, "text": text.strip()})
    if not kept:
        return None
    language = result["language"]
    if not isinstance(language, str) or not language.strip():
        raise ValueError
    return language, kept, trust


def _read(mp3: bytes, config: Settings | Parakeet) -> tuple:
    audio = _pcm(mp3)
    if not _heard(audio):
        return "no_speech", None, None, "[]", 0.0
    unclear = ("speech_not_understood", None, None, "[]", 0.0)
    if isinstance(config, Parakeet):
        proposal = config.candidate(mp3)
        if not proposal:
            return unclear
        segment, trust = proposal
        if not _plausible(segment["text"], segment["start"], segment["end"], audio):
            return unclear
        return "transcribed", segment["text"], "en", json.dumps([segment]), trust
    first = _candidate(_request(config.endpoint, config.model, mp3), audio)
    if first is None:
        return unclear
    language, segments, trust = first
    text = " ".join(s["text"] for s in segments)
    words = _words(text)
    if len(words) < 2:
        return unclear
    second = _candidate(_request(config.endpoint, config.verifier, mp3), audio)
    if (
        second is None
        or language != second[0]
        or words != _words(" ".join(s["text"] for s in second[1]))
    ):
        return unclear
    return "transcribed", text, language, json.dumps(segments), min(trust, second[2])


_SCHEMA = """
CREATE TABLE IF NOT EXISTS call_transcripts(
 call INTEGER PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE,
 run INTEGER NOT NULL REFERENCES runs(id), reader_version TEXT NOT NULL,
 model TEXT NOT NULL, version TEXT NOT NULL, verifier TEXT NOT NULL, verifier_version TEXT NOT NULL,
 status TEXT NOT NULL, text TEXT, language TEXT, segments TEXT NOT NULL, trust REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS transcript_failures(
 call INTEGER PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE,
 run INTEGER NOT NULL REFERENCES runs(id), profile TEXT NOT NULL,
 attempts INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS invalidate_transcript_failure AFTER UPDATE ON calls
WHEN OLD.mp3 IS NOT NEW.mp3 OR OLD.encrypted<>NEW.encrypted OR OLD.seconds IS NOT NEW.seconds
 OR OLD.event_key<>NEW.event_key OR OLD.run<>NEW.run OR OLD.status IS NOT NEW.status
BEGIN DELETE FROM transcript_failures WHERE call=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS invalidate_transcript AFTER UPDATE ON calls
WHEN OLD.mp3 IS NOT NEW.mp3 OR OLD.encrypted<>NEW.encrypted OR OLD.seconds IS NOT NEW.seconds
 OR OLD.event_key<>NEW.event_key OR OLD.run<>NEW.run OR OLD.status IS NOT NEW.status
BEGIN DELETE FROM call_transcripts WHERE call=OLD.id; END;
CREATE VIEW IF NOT EXISTS transcript_document AS
 SELECT c.event_key,c.utc,c.frequency_hz,c.protocol,t.* FROM call_transcripts t JOIN calls c ON c.id=t.call
 WHERE t.status='transcribed' AND c.encrypted=0;
"""


@contextmanager
def _gpu(lock, *, wait=False):
    if not lock:
        yield
        return
    with Path(lock).open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        free = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], timeout=5
        )
        if int(free) < 6144:
            raise BlockingIOError
        yield


def _read_mp3(path: str) -> bytes | str:
    """Read the MP3 or return a reason for a file failure."""
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return "missing_audio"
    except OSError, ValueError:
        return "unreadable_audio"


def _read_one(row, config):
    mp3 = _read_mp3(row["mp3"])
    if isinstance(mp3, str):
        return mp3
    try:
        return _read(mp3, config)
    except TimeoutError, subprocess.TimeoutExpired:
        return "timeout"
    except subprocess.CalledProcessError, EmptyAudio:
        return "invalid_audio"
    except RequestFailure as exc:
        return f"http_{exc.args[0]}"
    except HTTPException, ConnectionResetError, BrokenPipeError:
        return "http_error"
    except ValueError, TypeError, KeyError, OverflowError:
        return "invalid_response"


def _process(
    db: sqlite3.Connection,
    run: int,
    config: Settings | Parakeet | Cohere,
    call: int | None,
    counts: Counter,
    lock=None,
):
    db.executescript(_SCHEMA)
    # Locations can select different weights even with the same operator-supplied version.
    # Keep local paths and endpoint names out of transcript rows.
    settings = asdict(config)
    settings.pop("batch_size", None)
    reader = (
        VERSION
        + "-"
        + hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:16]
    )
    version = (reader, config.model, config.version, config.verifier, config.verifier_version)
    profile = json.dumps(version)
    pending = """ FROM calls c
            LEFT JOIN call_transcripts t ON t.call=c.id
            LEFT JOIN transcript_failures f ON f.call=c.id
            WHERE c.id>? AND (? IS NULL OR c.id=?) AND c.mp3 IS NOT NULL AND c.encrypted=0
            AND c.status IS NOT 'failed' AND (t.run IS NULL OR t.run<=?)
            AND (f.run IS NULL OR (f.run<=? AND (f.profile<>? OR f.attempts<? OR ? IS NOT NULL)))
            AND (t.call IS NULL OR
            (t.reader_version,t.model,t.version,t.verifier,t.verifier_version)<>(?,?,?,?,?))"""
    filters = (call, call, run, run, profile, MAX_ATTEMPTS, call, *version)
    last = 0 if call is None else call - 1
    refresh = 0.0

    def age():
        # Reuse the reader's eligibility check, including deferred and retried calls.
        # Use the producer's clock, never the time of the original transmission.
        stamp = db.execute(
            "SELECT min((SELECT unixepoch(coalesce(ended,started)) FROM runs WHERE id=c.run))"
            + pending,
            (0, *filters),
        ).fetchone()[0]
        telemetry.oldest(stamp)

    while True:
        rows = db.execute(
            "SELECT c.id,c.event_key,c.run,c.mp3" + pending + " ORDER BY c.id LIMIT ?",
            (last, *filters, config.batch_size if isinstance(config, Cohere) else 1),
        ).fetchall()
        if not rows:
            if telemetry.enabled() and (
                counts["failed"] or counts["superseded"] or counts["deferred"]
            ):
                age()
            else:
                telemetry.oldest(None)
            return
        if telemetry.enabled() and time.monotonic() >= refresh:
            age()
            refresh = time.monotonic() + 10
        last = rows[-1]["id"]
        try:
            if isinstance(config, Cohere):
                for row, result in config.read(rows, lock):
                    if result is None:
                        counts["deferred"] += 1
                    else:
                        _save(db, run, version, row, result, counts)
            else:
                row = rows[0]
                with _gpu(lock):
                    result = _read_one(row, config)
                _save(db, run, version, row, result, counts)
        except BlockingIOError:
            if telemetry.enabled():
                age()
            counts["deferred"] += 1
            return


def _save(db, run, version, row, result, counts):
    # No write lock during inference. Discard the result if harvest replaced the call.
    with db:
        if isinstance(result, str):
            failed = db.execute(
                """INSERT INTO transcript_failures(call,run,profile,attempts,reason)
                SELECT id,?,?,1,? FROM calls
                WHERE id=? AND event_key=? AND run=? AND mp3=? AND encrypted=0
                AND NOT EXISTS (SELECT 1 FROM call_transcripts WHERE call=calls.id AND run>=?)
                ON CONFLICT(call) DO UPDATE SET run=excluded.run,profile=excluded.profile,
                reason=excluded.reason,attempts=CASE WHEN profile=excluded.profile THEN attempts+1 ELSE 1 END
                WHERE excluded.run>=transcript_failures.run""",
                (run, json.dumps(version), result, *row, run),
            )
            counts["failed" if failed.rowcount else "superseded"] += 1
            return
        saved = db.execute(
            """INSERT INTO call_transcripts
           SELECT id,?,?,?,?,?,?,?,?,?,?,? FROM calls
           WHERE id=? AND event_key=? AND run=? AND mp3=? AND encrypted=0
           ON CONFLICT(call) DO UPDATE SET run=excluded.run,reader_version=excluded.reader_version,
           model=excluded.model,version=excluded.version,verifier=excluded.verifier,
           verifier_version=excluded.verifier_version,status=excluded.status,text=excluded.text,
           language=excluded.language,segments=excluded.segments,trust=excluded.trust
           WHERE excluded.run>call_transcripts.run""",
            (run, *version, *result, *row),
        )
        if saved.rowcount:
            db.execute("DELETE FROM transcript_failures WHERE call=? AND run<=?", (row["id"], run))
        counts[result[0] if saved.rowcount else "superseded"] += 1


def command(argv: list[str]) -> int:
    """Process each pending MP3 once, reporting only counts and elapsed time."""
    parser = argparse.ArgumentParser(prog="airsweeper listen transcribe")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument(
        "--config", type=Path, required=True, help="TOML file with a [speech] section"
    )
    parser.add_argument("--call", type=int, help="one calls.id")
    parser.add_argument("--watch", action="store_true", help="poll the store every 15 seconds")
    args = parser.parse_args(argv)
    if args.watch and args.call is not None:
        parser.error("--watch processes the whole queue")

    try:
        settings = tomllib.loads(args.config.read_text())
        backend = settings["speech"]
        if "airband" in backend:
            config = Automatic(**(backend | {"airband": Airband(**backend["airband"])}))
        elif "parakeet" in backend:
            config = Cohere(**backend)
        elif "directory" in backend:
            config = Parakeet(**backend)
        else:
            config = Settings(**backend)
        lock = settings.get("gpu", {}).get("lock")
        if not lock and (
            isinstance(config, (Cohere, Automatic)) or (args.watch and isinstance(config, Settings))
        ):
            raise ValueError
        if not args.database.is_file():
            raise ValueError
        speakers = Speakers(**settings.get("speakers", {}))
        telemetry.init("radio-transcribe", source=__file__, decoders=("transcribe",))
        with listen_store.run(args.database, asdict(config), "transcribe") as (db, run):
            if isinstance(config, Automatic):
                db.executescript(_SCHEMA)
            while True:
                counts = Counter()
                start = time.monotonic()
                job = telemetry.start(kind="command")
                job.phase("decode")
                try:
                    with job.reader("transcribe"):
                        if isinstance(config, Automatic):
                            process(
                                db,
                                run,
                                config,
                                args.call,
                                counts,
                                partial(_gpu, lock, wait=args.watch),
                            )
                        else:
                            _process(db, run, config, args.call, counts, lock)
                        if args.call is None:
                            counts["labels"] = speakers.update(db, run)
                    job.outcome("transcribe", counts["transcribed"], failed=bool(counts["failed"]))
                except BaseException:
                    job.finish(error=RuntimeError("speech job failed"))
                    raise
                elapsed = time.monotonic() - start
                job.stage(
                    "decode",
                    elapsed,
                    decoder="transcribe",
                    passed=counts["transcribed"],
                    results=counts["transcribed"],
                    failed=counts["failed"],
                )
                job.rows(counts["transcribed"])
                job.finish()
                if any(counts.values()) or not args.watch:
                    print(json.dumps(dict(counts, seconds=round(elapsed, 3))), flush=True)
                if not args.watch:
                    return int(bool(counts["failed"] or counts["deferred"]))
                time.sleep(15)
    except (
        OSError,
        ImportError,
        RuntimeError,
        HTTPException,
        subprocess.SubprocessError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
    ) as error:
        print(f"Transcription failed ({type(error).__name__})", file=sys.stderr)
        return 1
    finally:
        telemetry.shutdown()
