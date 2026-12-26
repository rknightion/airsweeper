"""An explicitly configured, read-only view of the private call store."""

import importlib
import re
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from starlette.background import BackgroundTask
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from airsweeper import listen_conversations, listen_enhance, listen_search, listen_store

PAGE = 12
MESSAGE_LIMIT = 100

# Both backends expose the same columns. Keep the optional transcript reader
# independent of the call schema so a store without speech recognition works.
_LOCAL = """SELECT c.id AS cid,c.utc AS at_utc,c.frequency_hz AS hz,c.protocol AS mode,
    c.encrypted,c.slot,c.seconds,c.source AS sender,c.recording AS rec,
    CASE WHEN json_extract(c.fields,'$.group')=0 THEN c.destination END AS recipient,
    coalesce(c.fields->>'talkgroup',CASE WHEN json_extract(c.fields,'$.group')=1
        THEN c.destination END) AS tg,
    CASE WHEN NOT c.encrypted THEN c.mp3 END AS audio,
    CASE WHEN NOT c.encrypted THEN {transcript} END AS transcript,
    {speaker} AS speaker,{saved_speaker} AS saved_speaker,m.conversation,m.ordinal,{copy} AS copy_of
    FROM calls c JOIN conversation_members m ON m.call=c.id {joins}"""
# Only used when the stored winner is hidden. The existing copy_of index bounds
# this lookup to one duplicate set. Match _part's quality order and use its UTC
# order (the member ordinal) to break ties.
_VISIBLE_COPY = """(SELECT alt.call FROM conversation_members alt JOIN calls r ON r.id=alt.call
    WHERE alt.copy_of=coalesce(m.copy_of,m.call) AND NOT r.hidden
    ORDER BY nullif(r.mp3,'') IS NOT NULL DESC,
        coalesce(CAST(nullif(r.fields->>'snr_db','') AS REAL),-1e999) DESC,
        coalesce(CAST(nullif(nullif(r.fields->>'level_db',''),0) AS REAL),-999) DESC,
        coalesce(r.seconds,0) DESC,alt.ordinal LIMIT 1)"""
_REPLICA = """SELECT e.id AS cid,e.t AS at_utc,e.freq_hz AS hz,p.name AS mode,
    e.encrypted,c.slot,c.audio_seconds AS seconds,e.fields->>'source' AS sender,e.recording_id AS rec,
    CASE WHEN e.fields->>'group'='false' THEN e.fields->>'destination' END AS recipient,
    coalesce(e.fields->>'talkgroup',CASE WHEN e.fields->>'group'='true'
        THEN e.fields->>'destination' END) AS tg,
    CASE WHEN NOT e.encrypted THEN c.mp3 END AS audio,
    CASE WHEN NOT e.encrypted THEN t.text END AS transcript,
    m.speaker,FALSE AS saved_speaker,m.conversation,m.ordinal,m.copy_of
    FROM call c JOIN event e ON e.id=c.event_id JOIN protocol p ON p.id=e.protocol_id
    JOIN conversation_members m ON m.call=e.id
    LEFT JOIN document t ON t.event_id=e.id AND t.part='transcript'"""
_LOCAL_MESSAGES = """SELECT id AS mid,recording AS rec,utc AS sent,frequency_hz AS hz,
    protocol AS mode,text,coalesce(fields->>'slot',fields->'decoded'->>'slot') AS slot
    FROM messages WHERE passed=1 AND NOT encrypted AND text IS NOT NULL"""
_PG_MESSAGES = """SELECT e.id AS mid,e.recording_id AS rec,e.t AS sent,e.freq_hz AS hz,
    p.name AS mode,d.text,coalesce(e.fields->>'slot',e.fields->'decoded'->>'slot') AS slot
    FROM event e JOIN document d ON d.event_id=e.id AND d.part='message'
    JOIN protocol p ON p.id=e.protocol_id WHERE e.kind='message' AND e.checked='passed' AND NOT e.encrypted"""


# Match automatic_document, but restrict the readings by call before aggregating.
# Even a failed reading with text blocks the reviewed fallback.
_AUTOMATIC_TEXT = """CASE WHEN EXISTS (
    SELECT 1 FROM automatic_transcripts a WHERE a.call=c.id AND a.text IS NOT NULL
) THEN (
    SELECT 'automatic, may contain mistakes' || char(10) ||
        group_concat(model || ' (' || version || ') ' || text, char(10))
    FROM (SELECT model,version,text FROM automatic_transcripts a WHERE a.call=c.id
        AND a.failure IS NULL AND a.text IS NOT NULL ORDER BY priority,run DESC,model,version)
) ELSE (SELECT d.text FROM transcript_document d WHERE d.call=c.id) END"""


def _parts(db, pg, *, feed=False, hide=False, transcript=True):
    if pg:
        return _REPLICA
    joins = ""
    speaker = "m.speaker"
    saved_speaker = "FALSE"
    text = "NULL"
    if transcript:
        objects = dict(
            db.execute("""SELECT name,type FROM sqlite_schema WHERE type IN ('table','view')
                AND name IN ('transcript_document','automatic_document','transcript_speakers')""")
        )
        if objects.get("transcript_document") == "view":
            if objects.get("automatic_document") == "view":
                text = _AUTOMATIC_TEXT
            else:
                joins += " LEFT JOIN transcript_document t ON t.call=c.id"
                text = "t.text"
        if objects.get("transcript_speakers") in ("table", "view"):
            joins += (
                " LEFT JOIN transcript_speakers s ON s.call=c.id AND s.conversation=m.conversation"
            )
            speaker = "coalesce(s.label,m.speaker)"
            saved_speaker = "s.label IS NOT NULL"
    copy = "m.copy_of"
    where = ""
    if feed:
        joins += " LEFT JOIN calls winner ON winner.id=m.copy_of"
        if hide:
            copy = "NULL"
            where = f""" WHERE NOT c.hidden AND (m.copy_of IS NULL
                OR (winner.hidden AND c.id={_VISIBLE_COPY}))"""
        else:
            copy = f"""CASE WHEN coalesce(winner.hidden,c.hidden)
                THEN nullif(coalesce({_VISIBLE_COPY},m.copy_of,m.call),m.call)
                ELSE m.copy_of END"""
    return (
        _LOCAL.format(
            joins=joins,
            speaker=speaker,
            saved_speaker=saved_speaker,
            transcript=text,
            copy=copy,
        )
        + where
    )


def _stamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not value.tzinfo:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _filters(query):
    tests = []
    params = []
    for name, condition in (
        ("from", "p.at_utc >= ?"),
        ("to", "p.at_utc < ?"),
        ("low", "p.hz >= ?"),
        ("high", "p.hz <= ?"),
        ("type", "lower(p.mode)=lower(?)"),
        ("group", "cast(p.tg as text)=?"),
        ("radio", "(p.sender=? OR p.recipient=?)"),
    ):
        if value := query.get(name, "").strip():
            if name in ("from", "to"):
                value = _stamp(value)
            if name in ("low", "high"):
                value = int(value)
                if not 0 <= value <= 10**13:
                    raise ValueError
            tests.append(condition)
            params.extend([value] * condition.count("?"))
    return " AND ".join(tests) or "TRUE", params


def _excerpt(text, position, length):
    # Leave context on both sides, keeping the original text and case.
    start = max(0, position - 1 - 40)
    stop = position - 1 + length + 40
    return ("…" if start else "") + text[start:stop] + ("…" if stop < len(text) else "")


def _feed(db, pg):
    return not pg and bool(db.execute("SELECT 1 FROM sqlite_schema WHERE name='feed'").fetchone())


def _feed_state(db, *, details=False):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='shared_publication'").fetchone():
        state = dict(
            db.execute("""SELECT refreshed,recordings,waiting,revision
                FROM feed CROSS JOIN shared_publication""").fetchone()
        )
    else:
        state = dict(
            db.execute("""SELECT refreshed,(SELECT count(*) FROM recordings) AS recordings
                FROM feed""").fetchone()
        )
    if details:
        state.update(
            dict(
                db.execute("""SELECT (SELECT sum(seconds)/3600.0 FROM recordings) AS hours,
            EXISTS(SELECT 1 FROM documents) AS transcripts""").fetchone()
            )
        )
    return state


def _cleaned(path, root):
    candidate = path.with_suffix(".listening.mp3")
    return (
        candidate
        if candidate.is_file()
        and not candidate.is_symlink()
        and candidate.resolve().is_relative_to(root.resolve())
        else None
    )


def _shared_cleaned(name, root, copies):
    if copies is not None and (original := listen_enhance.shared_original(name, root)):
        return listen_enhance.listening_copy(original, copies)
    return None


def _search(db, pg, query, root, *, shared=False, copies=None):
    feed = _feed(db, pg)
    hide = feed and query.get("all") != "1"
    mark = "%s" if pg else "?"
    end = (
        "p.at_utc + coalesce(p.seconds,0)*interval '1 second'"
        if pg
        else "julianday(p.at_utc)+coalesce(p.seconds,0)/86400.0"
    )
    sent = "n.sent" if pg else "julianday(n.sent)"
    related = f"""n.rec=p.rec AND n.hz=p.hz AND n.sent>=p.at_utc AND {sent}<={end}
        AND (n.slot IS NULL OR p.slot IS NULL OR cast(n.slot AS text)=cast(p.slot AS text))"""
    filters, params = _filters(query)
    offset = int(query.get("offset", 0))
    if not 0 <= offset <= 10000000:
        raise ValueError
    words = query.get("words", "").strip()
    contains = "strpos" if pg else "instr"
    position = f"{contains}(lower(n.text),lower(?))"
    tests = filters
    search_params = params
    if words:
        tests += f""" AND ({contains}(lower(p.transcript),lower(?))>0 OR EXISTS
            (SELECT 1 FROM notes n WHERE {related} AND {position}>0))"""
        search_params = [*params, words, words]
    source = f"""WITH parts AS ({_parts(db, pg, feed=feed, hide=hide)}),notes AS ({_PG_MESSAGES if pg else _LOCAL_MESSAGES})"""
    sql = f"""{source} SELECT g.id,g.start_utc,g.end_utc,g.reason,g.uncertain FROM conversations g
        WHERE g.id IN (SELECT p.conversation FROM parts p WHERE {tests})
        ORDER BY g.start_utc DESC,g.id LIMIT ? OFFSET ?"""
    if feed:
        sql = f"""{source} SELECT g.id,g.start_utc,g.end_utc,g.reason,g.uncertain FROM conversations g
            WHERE EXISTS (SELECT 1 FROM parts p WHERE p.conversation=g.id AND {tests})
            ORDER BY g.start_utc DESC,g.id LIMIT ? OFFSET ?"""
    hits = db.execute(sql.replace("?", mark), [*search_params, PAGE + 1, offset]).fetchall()
    items = []
    for key, start, stop, reason, uncertain in hits[:PAGE]:
        parts = []
        for row in db.execute(
            f"""{source} SELECT at_utc,hz,mode,slot,seconds,speaker,saved_speaker,tg,transcript,audio,copy_of,encrypted
            FROM parts WHERE conversation={mark} ORDER BY ordinal""",
            (key,),
        ):
            (
                utc,
                hz,
                mode,
                slot,
                seconds,
                speaker,
                saved,
                tg,
                text,
                audio,
                copy,
                encrypted,
            ) = row
            parts.append(
                {
                    "utc": _stamp(utc),
                    "hz": hz,
                    "mode": mode,
                    "slot": slot,
                    "seconds": seconds,
                    "speaker": speaker,
                    "saved_speaker": bool(saved),
                    "group": tg,
                    "transcript": text,
                    "copy": copy is not None,
                    "encrypted": bool(encrypted),
                    "cleaned": bool(
                        root
                        and audio
                        and copy is None
                        and (
                            _shared_cleaned(audio, root, copies)
                            if shared
                            else _cleaned(Path(audio), root)
                        )
                    ),
                    "playable": bool(root and audio and copy is None),
                }
            )
        messages = db.execute(
            f"""{source} SELECT DISTINCT n.mid,n.sent,n.mode,n.text FROM notes n
            JOIN parts p ON {related} WHERE p.conversation={mark}
            ORDER BY n.sent,n.mid LIMIT {MESSAGE_LIMIT + 1}""",
            (key,),
        ).fetchall()
        shown = messages[:MESSAGE_LIMIT]
        item = {
            "id": key,
            "start": _stamp(start),
            "end": _stamp(stop),
            "reason": reason,
            "uncertain": bool(uncertain),
            "parts": parts,
            "messages": [
                {"utc": _stamp(t), "mode": mode, "text": text} for _, t, mode, text in shown
            ],
            "more_messages": len(messages) > MESSAGE_LIMIT,
        }
        if words and item["more_messages"]:
            # Use the same call filters as the search. In display order, a first
            # match outside the window means no qualifying match is on screen.
            sql = f"""{source} SELECT DISTINCT n.mid,n.sent,n.mode,n.text,{position} FROM notes n
                JOIN parts p ON {related} WHERE p.conversation=? AND {filters} AND {position}>0
                ORDER BY n.sent,n.mid LIMIT 1"""
            match = db.execute(sql.replace("?", mark), (words, key, *params, words)).fetchone()
            if match is not None:
                mid, sent_at, mode, text, found = match
                if all(row[0] != mid for row in shown):
                    item["message_match"] = {
                        "utc": _stamp(sent_at),
                        "mode": mode,
                        "text": _excerpt(text, found, len(words)),
                    }
        items.append(item)
    result = {"items": items, "more": len(hits) > PAGE}
    if shared:
        result["shared"] = True
    if feed:
        result["feed"] = _feed_state(db, details=True)
    return result


@contextmanager
def _store(folder, web):
    root = folder.root / web.conversation_audio if web.conversation_audio else None
    if web.conversation_dsn_file:
        pg = importlib.import_module("psycopg")
        try:
            with pg.connect(
                listen_search.private(folder.root / web.conversation_dsn_file), connect_timeout=5
            ) as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                db.execute("SET LOCAL search_path=radio,public")
                db.execute("SET LOCAL statement_timeout='20s'")
                yield db, True, root
        except pg.Error as error:
            raise OSError from error
    else:
        path = folder.root / web.conversation_database
        if not path.is_file():
            raise OSError
        with closing(listen_store._open(path, read_only=True, allow_feed=True)) as db:
            db.execute("BEGIN")
            yield db, False, root or path.parent


def _files(db, pg, key, root, query, *, shared=False, copies=None):
    feed = _feed(db, pg)
    hide = feed and query.get("all") != "1"
    if not root or not re.fullmatch("[0-9a-f]{64}", key):
        raise FileNotFoundError
    mark = "%s" if pg else "?"
    rows = db.execute(
        f"""WITH parts AS ({_parts(db, pg, feed=feed, hide=hide, transcript=False)})
        SELECT audio,at_utc,seconds FROM parts WHERE conversation={mark}
        AND copy_of IS NULL AND audio IS NOT NULL ORDER BY ordinal""",
        (key,),
    )
    result = []
    for name, start, seconds in rows:
        if shared:
            path = listen_enhance.shared_original(name, root)
            if path is None:
                raise FileNotFoundError
            if copies is not None and query.get("original") != "1":
                path = listen_enhance.listening_copy(path, copies) or path
        else:
            path = Path(name).resolve(strict=True)
            if (
                path.suffix != ".mp3"
                or not path.is_relative_to(root.resolve())
                or not path.is_file()
            ):
                raise FileNotFoundError
            if query.get("original") != "1":
                path = _cleaned(path, root) or path
        result.append((path, _stamp(start), seconds))
    if not result:
        raise FileNotFoundError
    return result


def routes(folder, web):
    """Search and play only when the operator explicitly selected a private store."""
    rendering = threading.Lock()

    def handle(request, *, status=False):
        if not (web.conversation_database or web.conversation_dsn_file):
            return JSONResponse(
                {
                    "error": "Set conversation_database or conversation_dsn_file under [web] to search calls."
                },
                404,
            )
        if status and web.conversation_dsn_file:
            return JSONResponse({"feed": None})
        try:
            with _store(folder, web) as (db, pg, root):
                if status:
                    return JSONResponse({"feed": _feed_state(db) if _feed(db, pg) else None})
                shared = not pg and listen_enhance.shared_snapshot(db)
                copies = None
                if shared and root:
                    root = root.resolve()
                    if web.conversation_copies:
                        # The optional copy mount must not make originals unavailable.
                        with suppress(OSError, ValueError):
                            copies = listen_enhance.private_copies(
                                folder.root / web.conversation_copies, root
                            )
                if "key" not in request.path_params:
                    return JSONResponse(
                        _search(db, pg, request.query_params, root, shared=shared, copies=copies)
                    )
                files = _files(
                    db,
                    pg,
                    request.path_params["key"],
                    root,
                    request.query_params,
                    shared=shared,
                    copies=copies,
                )
        except FileNotFoundError:
            return JSONResponse({"error": "Audio unavailable"}, 404)
        except ValueError, OverflowError:
            return JSONResponse({"error": "Check the dates and frequencies."}, 400)
        except ImportError, OSError, sqlite3.Error:
            return JSONResponse(
                {"error": "Conversation store unavailable. Check the settings and grouping."}, 503
            )
        if len(files) == 1:
            return FileResponse(files[0][0], media_type="audio/mpeg")
        if not rendering.acquire(timeout=0.5):
            return JSONResponse({"error": "Another conversation is being prepared."}, 409)
        work = tempfile.TemporaryDirectory()
        output = Path(work.name) / "conversation.mp3"
        try:
            listen_conversations.render_parts(files, output)
        except OSError, ValueError, subprocess.SubprocessError:
            work.cleanup()
            return JSONResponse({"error": "Could not prepare audio."}, 503)
        finally:
            rendering.release()
        return FileResponse(
            output, media_type="audio/mpeg", background=BackgroundTask(work.cleanup)
        )

    def status(request):
        return handle(request, status=True)

    return [
        Route("/api/conversations", handle),
        Route("/api/conversations/status", status),
        Route("/api/conversations/{key}.mp3", handle),
    ]
