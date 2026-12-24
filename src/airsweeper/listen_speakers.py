"""Label single-speaker transmissions within one local conversation at a time."""

import importlib
import sqlite3
from functools import cached_property
from pathlib import Path

import numpy as np

from airsweeper.listen.analogue import PROFILES


class Speakers:
    """Prefer radio sources. Compare only anonymous speech, discarding vectors after each group."""

    def __init__(self, model: str):
        self.model = model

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

    def labels(self, rows):
        """Resolve sources before audio. A weak match stays unknown."""
        radios = {}
        voices = {}
        next_id = 1
        for call, mode, source, path, status in rows:
            source = str(source or "").strip()
            if mode not in PROFILES and source.lower() not in {"", "0", "unknown", "none"}:
                if source not in radios:
                    radios[source] = next_id
                    next_id += 1
                yield call, f"speaker {radios[source]}", "radio"
                continue
            if status == "no_speech" or not path or not self.model:
                yield call, None, "unknown"
                continue
            vector = self._voice(path)
            if vector is None:
                yield call, None, "unknown"
                continue
            scores = sorted(((float(vector @ v), k) for k, v in voices.items()), reverse=True)
            if not scores or scores[0][0] < 0.35:
                who = next_id
                next_id += 1
                voices[who] = vector
            elif scores[0][0] >= 0.55 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.1):
                who = scores[0][1]
            else:
                yield call, None, "unknown"
                continue
            yield call, f"speaker {who}", "audio"

    def update(self, db: sqlite3.Connection) -> int:
        """Run after grouping. Rebuilding membership invalidates labels by cascade."""
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='conversation_members'"
        ).fetchone():
            return 0
        db.execute("""CREATE TABLE IF NOT EXISTS transcript_speakers(
            conversation TEXT NOT NULL, call INTEGER PRIMARY KEY REFERENCES conversation_members(call) ON DELETE CASCADE,
            label TEXT, method TEXT NOT NULL)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS drop_speaker AFTER DELETE ON call_transcripts
            BEGIN DELETE FROM transcript_speakers WHERE call=OLD.call; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS refresh_speaker AFTER UPDATE ON call_transcripts
            BEGIN DELETE FROM transcript_speakers WHERE call=NEW.call; END""")
        groups = db.execute("""SELECT DISTINCT m.conversation FROM conversation_members m
            JOIN call_transcripts t ON t.call=m.call
            LEFT JOIN transcript_speakers s ON s.call=m.call AND s.conversation=m.conversation
            WHERE s.call IS NULL AND m.copy_of IS NULL""").fetchall()
        total = 0
        sql = """SELECT c.id,c.protocol,c.source,c.mp3,t.status FROM conversation_members m
            JOIN calls c ON m.call=c.id JOIN call_transcripts t ON t.call=c.id
            WHERE m.conversation=? AND m.copy_of IS NULL AND c.encrypted=0 ORDER BY m.ordinal"""
        for group in groups:
            rows = db.execute(sql, tuple(group)).fetchall()
            labels = list(self.labels(rows))
            with db:
                db.execute("BEGIN IMMEDIATE")
                if rows != db.execute(sql, tuple(group)).fetchall():
                    continue
                db.executemany(
                    """INSERT INTO transcript_speakers VALUES(?,?,?,?)
                    ON CONFLICT(call) DO UPDATE SET conversation=excluded.conversation,
                    label=excluded.label,method=excluded.method""",
                    [(group[0], *label) for label in labels],
                )
                total += len(labels)
        return total
