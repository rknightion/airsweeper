"""Label single-speaker transmissions within one local conversation at a time."""

import importlib
import json
import sqlite3
import subprocess
from functools import cached_property
from pathlib import Path

import numpy as np

from airsweeper.listen.analogue import PROFILES


class Speakers:
    """Prefer radio sources. Compare only anonymous speech, discarding vectors after each group."""

    def __init__(self, model: str = "", version: str = "1", threshold: float = 0.55):
        if not isinstance(model, str) or not isinstance(version, str) or not version.strip():
            raise ValueError
        if isinstance(threshold, bool) or not 0.35 <= threshold <= 1:
            raise ValueError
        self.model = model
        self.threshold = float(threshold)
        self.profile = json.dumps([model, version, self.threshold]) if model else "off"

    @cached_property
    def extractor(self):
        so = importlib.import_module("sherpa_onnx")
        config = so.SpeakerEmbeddingExtractorConfig(model=self.model, num_threads=1, provider="cpu")
        return so.SpeakerEmbeddingExtractor(config)

    def _voice(self, path: str):
        from airsweeper.listen_transcribe import _pcm

        samples = _pcm(Path(path).read_bytes(), 16000)
        if len(samples) < 16000:
            return None
        stream = self.extractor.create_stream()
        stream.accept_waveform(16000, samples)
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            return None
        vector = np.asarray(self.extractor.compute(stream))
        norm = np.linalg.norm(vector)
        return vector / norm if norm > 0 else None

    def labels(self, rows, radios):
        """Resolve sources before audio. A weak match stays unknown."""
        reserved = set(radios.values())
        voices = {}
        next_id = 1
        for call, mode, source, path, status in rows:
            while next_id in reserved:
                next_id += 1
            source = str(source or "").strip()
            if mode not in PROFILES and source.lower() not in {"", "0", "unknown", "none"}:
                if source not in radios:
                    radios[source] = next_id
                    next_id += 1
                yield call, f"speaker {radios[source]}", "radio", None, None
                continue
            reason = None
            vector = None
            if status == "no_speech":
                reason = "no_speech"
            elif not self.model:
                reason = "disabled"
            elif not path:
                reason = "missing_audio"
            else:
                try:
                    vector = self._voice(path)
                except FileNotFoundError:
                    reason = "missing_audio"
                except TimeoutError, subprocess.TimeoutExpired:
                    reason = "timeout"
                except OSError:
                    reason = "unreadable_audio"
                except subprocess.CalledProcessError, ValueError:
                    reason = "invalid_audio"
            if vector is None:
                yield call, None, "unknown", self.profile, reason or "insufficient_audio"
                continue
            scores = sorted(((float(vector @ v), k) for k, v in voices.items()), reverse=True)
            if not scores or scores[0][0] < 0.35:
                who = next_id
                next_id += 1
                voices[who] = vector
            elif scores[0][0] >= self.threshold and (
                len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.1
            ):
                who = scores[0][1]
            else:
                yield call, None, "unknown", self.profile, "ambiguous"
                continue
            yield call, f"speaker {who}", "audio", self.profile, None

    def update(self, db: sqlite3.Connection, run: int = 0) -> int:
        """Run after grouping. Rebuilding membership invalidates labels by cascade."""
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='conversation_members'"
        ).fetchone():
            return 0
        db.execute("""CREATE TABLE IF NOT EXISTS transcript_speakers(
            conversation TEXT NOT NULL, call INTEGER PRIMARY KEY REFERENCES conversation_members(call) ON DELETE CASCADE,
            label TEXT, method TEXT NOT NULL)""")
        columns = {r[1] for r in db.execute("PRAGMA table_info(transcript_speakers)")}
        for name in ("profile", "reason"):
            if name not in columns:
                db.execute(f"ALTER TABLE transcript_speakers ADD COLUMN {name} TEXT")
        db.execute("""CREATE TABLE IF NOT EXISTS speaker_watcher(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), run INTEGER NOT NULL)""")
        with db:
            if not db.execute(
                """INSERT INTO speaker_watcher VALUES(1,?)
                ON CONFLICT(singleton) DO UPDATE SET run=excluded.run
                WHERE excluded.run>=speaker_watcher.run""",
                (run,),
            ).rowcount:
                return 0
        db.execute("""CREATE TRIGGER IF NOT EXISTS drop_speaker AFTER DELETE ON call_transcripts
            BEGIN DELETE FROM transcript_speakers WHERE call=OLD.call; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS refresh_speaker AFTER UPDATE ON call_transcripts
            BEGIN DELETE FROM transcript_speakers WHERE call=NEW.call; END""")
        source_table = "call_transcripts"
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='automatic_status'").fetchone():
            source_table = "automatic_status"
            db.execute("""CREATE TRIGGER IF NOT EXISTS drop_auto_speaker AFTER DELETE ON automatic_transcripts
                BEGIN DELETE FROM transcript_speakers WHERE call=OLD.call; END""")
        groups = db.execute(
            f"""SELECT DISTINCT m.conversation FROM conversation_members m
            JOIN {source_table} t ON t.call=m.call
            LEFT JOIN transcript_speakers s ON s.call=m.call AND s.conversation=m.conversation
            JOIN calls c ON c.id=m.call AND c.encrypted=0
            WHERE m.copy_of IS NULL AND (s.call IS NULL OR
            (s.method<>'radio' AND s.profile IS NOT ?))""",
            (self.profile,),
        ).fetchall()
        total = 0
        sql = f"""SELECT c.id,c.protocol,c.source,c.mp3,t.status FROM conversation_members m
            JOIN calls c ON m.call=c.id JOIN {source_table} t ON t.call=c.id
            WHERE m.conversation=? AND m.copy_of IS NULL AND c.encrypted=0 ORDER BY m.ordinal"""
        for group in groups:
            rows = db.execute(sql, tuple(group)).fetchall()
            # Keep existing radio numbers even when an earlier anonymous turn gains a label.
            radios = {
                str(source).strip(): int(label.split()[-1])
                for source, label in db.execute(
                    """SELECT c.source,s.label FROM transcript_speakers s JOIN calls c ON c.id=s.call
                WHERE s.conversation=? AND s.method='radio'""",
                    tuple(group),
                )
            }
            labels = list(self.labels(rows, radios))
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT run FROM speaker_watcher").fetchone()[0] != run:
                    return total
                if rows != db.execute(sql, tuple(group)).fetchall():
                    continue
                db.executemany(
                    """INSERT INTO transcript_speakers(conversation,call,label,method,profile,reason) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(call) DO UPDATE SET conversation=excluded.conversation,
                    label=excluded.label,method=excluded.method,profile=excluded.profile,reason=excluded.reason""",
                    [(group[0], *label) for label in labels],
                )
                total += len(labels)
        return total
