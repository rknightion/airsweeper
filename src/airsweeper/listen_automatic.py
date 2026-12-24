"""Independent model readings for private search on clear harvest calls."""

import json
import math
import subprocess
import time
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

import numpy as np

from airsweeper import telemetry
from airsweeper.listen_cohere import decode_batch

_SCHEMA = """
CREATE TABLE IF NOT EXISTS automatic_transcripts(
 call INTEGER NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
 model TEXT NOT NULL, version TEXT NOT NULL, run INTEGER NOT NULL REFERENCES runs(id),
 priority INTEGER NOT NULL, text TEXT, language TEXT, segments TEXT NOT NULL,
 quality REAL CHECK(quality BETWEEN 0 AND 1), failure TEXT, attempts INTEGER NOT NULL,
 PRIMARY KEY(call,model,version));
CREATE TRIGGER IF NOT EXISTS invalidate_automatic AFTER UPDATE ON calls
WHEN OLD.mp3 IS NOT NEW.mp3 OR OLD.encrypted<>NEW.encrypted OR OLD.seconds IS NOT NEW.seconds
 OR OLD.event_key<>NEW.event_key OR OLD.run<>NEW.run OR OLD.status IS NOT NEW.status
 OR OLD.protocol<>NEW.protocol
BEGIN DELETE FROM automatic_transcripts WHERE call=OLD.id; END;
CREATE VIEW IF NOT EXISTS automatic_search AS
 SELECT call,'automatic, may contain mistakes' || char(10) ||
 group_concat(model || ' (' || version || ') ' || text, char(10)) AS text
 FROM (SELECT a.* FROM automatic_transcripts a JOIN calls c ON c.id=a.call
       WHERE c.encrypted=0 AND a.failure IS NULL AND a.text IS NOT NULL
       ORDER BY call,priority,run DESC,model,version)
 GROUP BY call;
CREATE VIEW IF NOT EXISTS automatic_document AS
 SELECT * FROM automatic_search
 UNION ALL SELECT d.call,d.text FROM transcript_document d WHERE NOT EXISTS(
 SELECT 1 FROM automatic_transcripts a WHERE a.call=d.call AND a.text IS NOT NULL);
CREATE VIEW IF NOT EXISTS automatic_status AS
 SELECT call, 'automatic' AS status FROM automatic_transcripts WHERE failure IS NULL GROUP BY call
 UNION ALL SELECT t.call,t.status FROM call_transcripts t WHERE NOT EXISTS(
 SELECT 1 FROM automatic_transcripts a WHERE a.call=t.call AND a.failure IS NULL);
"""


@dataclass(frozen=True)
class Airband:
    endpoint: str
    model: str
    version: str
    protocols: tuple[str, ...] = ("airband-am", "military-am")

    def __post_init__(self):
        from airsweeper.listen_transcribe import validate_endpoint

        validate_endpoint(self.endpoint)
        if (
            not isinstance(self.protocols, (tuple, list))
            or not self.protocols
            or not all(
                isinstance(v, str) and v.strip()
                for v in (self.model, self.version, *self.protocols)
            )
        ):
            raise ValueError


@dataclass(frozen=True)
class Automatic:
    python: str
    directory: str
    version: str
    airband: Airband
    batch_size: int = 24
    model = "cohere-transcribe-2"

    def __post_init__(self):
        if type(self.batch_size) is not int or not 1 <= self.batch_size <= 32:
            raise ValueError
        if self.model == self.airband.model or not all(
            isinstance(v, str) and v.strip() for v in (self.python, self.directory, self.version)
        ):
            raise ValueError


def _atc(config, mp3):
    from airsweeper.listen_transcribe import _request

    response = _request(config.endpoint, config.model, mp3)
    text = response["text"].strip()
    segments = []
    for s in response["segments"]:
        score = None
        if "avg_logprob" in s and "no_speech_prob" in s:
            p, quiet = float(s["avg_logprob"]), float(s["no_speech_prob"])
            if math.isfinite(p) and p <= 0 and 0 <= quiet <= 1:
                score = min(math.exp(p), 1 - quiet)
        segments.append(
            {
                "text": s["text"],
                "start": float(s["start"]),
                "end": float(s["end"]),
                "confidence": score,
            }
        )
    return _result(text, segments, response.get("language"))


def _result(text, segments, language):
    if language is not None and not isinstance(language, str):
        raise TypeError
    for part in segments:
        if not isinstance(part["text"], str):
            raise TypeError
        start, end, quality = part["start"], part["end"], part["confidence"]
        if not 0 <= start <= end < math.inf or (quality is not None and not 0 <= quality <= 1):
            raise ValueError
    scores = [s["confidence"] for s in segments]
    quality = min(scores) if text and scores and None not in scores else None
    return text or None, language, json.dumps(segments, allow_nan=False), quality


def _decode(config, samples, gpu):
    with gpu():
        try:
            return decode_batch(config.python, config.directory, samples)
        except (BlockingIOError, subprocess.TimeoutExpired, ValueError) as error:
            if len(samples) == 1:
                if isinstance(error, BlockingIOError):
                    return [None]
                return [
                    "timeout"
                    if isinstance(error, subprocess.TimeoutExpired)
                    else "invalid_response"
                ]
    middle = len(samples) // 2
    return _decode(config, samples[:middle], gpu) + _decode(config, samples[middle:], gpu)


def _batch(config, rows, gpu):
    from airsweeper.listen_transcribe import RequestFailure, _pcm

    pending = []
    for row in rows:
        # A harvest call can last 30 minutes. Release earlier PCM before
        # decoding another long file, even with a large configured batch.
        if pending and sum(len(a) for _, a in pending) >= 240 * 16000:
            yield from _cohere(config, pending, gpu)
            pending.clear()
        try:
            mp3 = Path(row["mp3"]).read_bytes()
        except FileNotFoundError:
            yield row, "missing_audio"
            continue
        except OSError, ValueError:
            yield row, "unreadable_audio"
            continue
        try:
            if isinstance(config, Airband):
                yield row, _atc(config, mp3)
            else:
                audio = _pcm(mp3, 16000).astype(np.float32)
                pending.append((row, audio))
        except BlockingIOError:
            raise
        except TimeoutError, subprocess.TimeoutExpired:
            yield row, "timeout"
        except subprocess.CalledProcessError:
            yield row, "invalid_audio"
        except RequestFailure as exc:
            yield row, f"http_{exc.args[0]}"
        except HTTPException, ConnectionError:
            yield row, "http_error"
        except ValueError, TypeError, KeyError, AttributeError, OverflowError:
            yield row, "invalid_response"
    if pending:
        yield from _cohere(config, pending, gpu)


def _cohere(config, pending, gpu):
    step = 28 * 16000
    chunks = [a[j : j + step] for _, a in pending for j in range(0, len(a), step)]
    parts = []
    for first in range(0, len(chunks), config.batch_size):
        parts.extend(_decode(config, chunks[first : first + config.batch_size], gpu))
    offset = 0
    for row, audio in pending:
        count = math.ceil(len(audio) / step)
        pieces = parts[offset : offset + count]
        offset += count
        if any(p is None for p in pieces):
            yield row, None
            continue
        if failure := next((p for p in pieces if isinstance(p, str)), None):
            yield row, failure
            continue
        try:
            for i, p in enumerate(pieces):
                p["start"] += 28 * i
                p["end"] += 28 * i
            yield (
                row,
                _result(
                    " ".join(p["text"].strip() for p in pieces if p["text"].strip()), pieces, "en"
                ),
            )
        except ValueError, TypeError, KeyError, AttributeError, OverflowError:
            yield row, "invalid_response"


def _save(db, run, row, config, result, counts):
    if result is None:
        counts["deferred"] += 1
        return
    failure = result if isinstance(result, str) else None
    text, lang, segments, quality = (None, None, "[]", None) if failure else result
    with db:
        saved = db.execute(
            """INSERT INTO automatic_transcripts
            SELECT id,?,?,?,?,?,?,?,?,?,1 FROM calls
            WHERE id=? AND event_key=? AND run=? AND mp3=? AND protocol=? AND encrypted=0
            AND status IS NOT 'failed'
            ON CONFLICT(call,model,version) DO UPDATE SET
            run=excluded.run,text=excluded.text,language=excluded.language,segments=excluded.segments,
            quality=excluded.quality,failure=excluded.failure,attempts=attempts+1
            WHERE automatic_transcripts.failure IS NOT NULL AND excluded.run>=automatic_transcripts.run""",
            (
                config.model,
                config.version,
                run,
                int(not isinstance(config, Airband)),
                text,
                lang,
                segments,
                quality,
                failure,
                *row,
            ),
        )
    status = "failed" if failure else "transcribed" if text else "empty"
    counts[status if saved.rowcount else "superseded"] += 1


def process(db, run, config, call, counts, gpu):
    """Consume the harvest writer's committed MP3s, independently for each model."""
    from airsweeper.listen_transcribe import MAX_ATTEMPTS

    db.executescript(_SCHEMA)
    # A continuous harvest must not starve the second model.
    stop = db.execute("SELECT coalesce(max(id),0) FROM calls").fetchone()[0]
    for engine in (config, config.airband):
        last = 0
        air = isinstance(engine, Airband)
        sql = """ FROM calls c LEFT JOIN automatic_transcripts a
            ON a.call=c.id AND a.model=? AND a.version=?
            WHERE c.id>? AND c.id<=? AND (? IS NULL OR c.id=?) AND c.mp3 IS NOT NULL
            AND c.status IS NOT 'failed' AND c.encrypted=0
            AND (a.call IS NULL OR (a.failure IS NOT NULL AND a.run<=?
              AND (a.attempts<? OR ? IS NOT NULL)))"""
        params = (stop, call, call, run, MAX_ATTEMPTS, call)
        if air:
            sql += " AND c.protocol IN (SELECT value FROM json_each(?))"
            params += (json.dumps(engine.protocols),)
        while True:
            rows = db.execute(
                "SELECT c.id,c.event_key,c.run,c.mp3,c.protocol" + sql + " ORDER BY c.id LIMIT ?",
                (engine.model, engine.version, last, *params, config.batch_size),
            ).fetchall()
            if not rows:
                break
            if telemetry.enabled():
                telemetry.oldest(
                    db.execute(
                        "SELECT unixepoch(coalesce(ended,started)) FROM runs WHERE id=?",
                        (rows[0]["run"],),
                    ).fetchone()[0]
                )
            try:
                results = _batch(engine, rows, gpu)
                if air:
                    # Share one turn across short requests. Release the card before writing.
                    ready = []
                    with gpu():
                        deadline = time.monotonic() + 15
                        for item in results:
                            ready.append(item)
                            if time.monotonic() >= deadline:
                                break
                    results = iter(ready)
                for row, result in results:
                    last = row["id"]
                    _save(db, run, row, engine, result, counts)
                if not air:
                    last = rows[-1]["id"]
            except BlockingIOError:
                counts["deferred"] += 1
                return
    if not counts["deferred"] and not counts["failed"]:
        telemetry.oldest(None)
