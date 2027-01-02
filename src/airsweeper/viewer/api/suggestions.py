"""Possible names stay apart from the names that the owner has chosen."""

from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper.viewer import content, ids, refresh
from airsweeper.viewer.api.changes import _uuid, body, tables
from airsweeper.viewer.edits import store
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query import match

_MAX_REVIEW = 200
_MAX_COUNT = 10_000
_FILTER = """(%(source)s='' OR strpos(lower(c.proposal->>'source'), lower(%(source)s))>0)
    AND (%(support)s='' OR c.proposal->'context_only'=to_jsonb(%(context)s::boolean))"""


def _stale() -> Problem:
    return Problem("stale", "This suggestion has changed or closed. Refresh Names.", 409)


async def suggestions(request: Request) -> JSONResponse:
    """List open suggestions, match item identities and tunings, or give evidence for one subject."""
    subject = request.query_params.get("subject")
    matches = request.query_params.getlist("match")
    if subject is not None and matches:
        raise Problem("bad_target", "Choose one subject or a list of matches.")
    requested = [ids.Identity.parse(s) for s in matches]
    wanted = [str(one) for one in requested]
    explicit = set(wanted)
    # A scoped identity also matches suggestions saved for its unscoped fallback.
    fallbacks: dict[str, list[str]] = {}
    for who in requested:
        if who.scheme != "channel" and who.network:
            plain = str(ids.Identity(who.scheme, who.value))
            fallbacks.setdefault(plain, []).append(str(who))
            if plain not in wanted:
                wanted.append(plain)
    if subject is not None:
        subject = str(ids.Identity.parse(subject))
    source = request.query_params.get("source", "").strip()
    support = request.query_params.get("support", "")
    review = request.query_params.get("review") == "yes" or bool(source or support)
    if len(source) > 200 or (source and not source.isprintable()):
        raise Problem("bad_source", "Give an evidence source of up to 200 characters.")
    if support not in ("", "name", "context") or (matches and review):
        raise Problem("bad_support", "Filter the review queue by name or background only.")
    page = _MAX_REVIEW + 1
    values = {
        "subject": subject,
        "matching": bool(matches),
        "matches": wanted,
        "source": source,
        "support": support,
        "context": support == "context",
        "limit": page if review else None,
        "offset": 0,
    }
    reply: dict[str, Any] = {
        "writable": bool(request.app.state.settings.edit_dsn),
        "suggestions": [],
    }
    async with (
        tables(request.app.state.db.read()) as conn,
        conn.cursor(row_factory=dict_row) as rows,
    ):
        # A read-only search copy can serve identity pages without any edit schema.
        if not await refresh.existing(conn, "viewer.name_target"):
            if matches:
                return JSONResponse(reply)
            raise Problem("not_migrated", "Run the viewer migration to use suggestions.", 503)
        found = []
        saved: dict[str, str] = {}
        while True:
            await rows.execute(
                f"""SELECT t.subject,t.uses,t.frames,n.name,
                    count(c.id) AS count,(array_agg(c.proposal->>'name' ORDER BY c.priority))[1] AS possible
                FROM viewer.name_target t LEFT JOIN viewer.name n ON n.identity=t.subject
                LEFT JOIN viewer.open_candidate c ON c.subject=t.subject AND {_FILTER}
                WHERE (%(subject)s::text IS NULL OR t.subject=%(subject)s)
                    AND (NOT %(matching)s OR t.subject=ANY(%(matches)s) OR t.tunings && %(matches)s::text[])
                GROUP BY t.subject,n.name
                HAVING count(c.id)>0 OR (%(matching)s AND n.name IS NOT NULL)
                ORDER BY t.uses DESC,t.frames DESC,t.subject
                LIMIT %(limit)s OFFSET %(offset)s""".encode(),
                values,
            )
            batch = await rows.fetchall()
            if batch:
                keys = [row["subject"] for row in batch]
                saved.update(await match.names(conn, keys + wanted if requested else keys))
            for row in batch:
                if (
                    row["subject"] in fallbacks
                    and row["subject"] not in explicit
                    and all(scoped in saved for scoped in fallbacks[row["subject"]])
                ):
                    continue
                if match.named_subject(saved, row["subject"]):
                    if not matches:
                        continue
                    row["name"] = match.subject_name(saved, row["subject"])
                    row["count"] = 0
                    row["possible"] = None
                found.append(row)
            # Skip named protocol aliases before deciding the review page and its `more` flag.
            if not review or len(found) > _MAX_REVIEW or len(batch) < page:
                break
            values["offset"] += len(batch)
        if subject and found:
            if match.named_subject(saved, found[0]["subject"]):
                found[0]["candidates"] = []
            else:
                await rows.execute(
                    f"""SELECT id::text,proposal FROM viewer.open_candidate c
                    WHERE subject=%(subject)s AND {_FILTER} ORDER BY priority LIMIT %(limit)s""".encode(),
                    values,
                )
                choices = []
                async for row in rows:
                    proposal = row["proposal"]
                    if not review:
                        proposal.pop("imported_at", None)
                    choices.append(proposal | {"id": row["id"]})
                found[0]["candidates"] = choices[:_MAX_REVIEW] if review else choices
        if review:
            reply["more"] = bool(
                len(found) > _MAX_REVIEW or (subject and found and found[0]["count"] > _MAX_REVIEW)
            )
            found = found[:_MAX_REVIEW]
    return JSONResponse(reply | {"suggestions": found})


async def overview(request: Request) -> JSONResponse:
    """Count open name candidates, including background evidence, without returning their content."""
    count = 0
    more = False
    page = _MAX_COUNT + 1
    async with tables(request.app.state.db.read(2)) as conn:
        if await refresh.existing(conn, "viewer.open_candidate"):
            after: UUID | None = None
            while True:
                if after is None:
                    rows = await conn.execute(
                        "SELECT id,subject FROM viewer.open_candidate ORDER BY id LIMIT %s",
                        (page,),
                    )
                else:
                    rows = await conn.execute(
                        "SELECT id,subject FROM viewer.open_candidate WHERE id>%s ORDER BY id LIMIT %s",
                        (after, page),
                    )
                batch = await rows.fetchall()
                if not batch:
                    break
                saved = await match.names(conn, [subject for _, subject in batch])
                for _, subject in batch:
                    if not match.named_subject(saved, subject):
                        count += 1
                        if count > _MAX_COUNT:
                            more = True
                            break
                if more or len(batch) < page:
                    break
                after = batch[-1][0]
    reply = {"open_count": min(count, _MAX_COUNT)}
    return JSONResponse(reply | ({"more": True} if more else {}))


async def preview(request: Request) -> JSONResponse:
    """Show a small sample of recent calls at an open candidate's exact channel tuning."""
    subject = ids.Identity.parse(request.query_params.get("subject", ""))
    hz = subject.value
    if subject.scheme != "channel" or not (hz.isascii() and hz.isdecimal() and len(hz) <= 16):
        return JSONResponse({"calls": []})
    async with (
        tables(request.app.state.db.read(2)) as conn,
        conn.cursor(row_factory=dict_row) as rows,
    ):
        exists = await conn.execute(
            "SELECT 1 FROM viewer.open_candidate WHERE subject=%s LIMIT 1", (str(subject),)
        )
        if not await exists.fetchone():
            return JSONResponse({"calls": []})
        if match.named_subject(await match.names(conn, [str(subject)]), str(subject)):
            return JSONResponse({"calls": []})
        # Both layouts index exact frequency and time. In a monthly copy skip the frame leaves.
        events = "hot_event" if await refresh.existing(conn, "radio.hot_event") else "event"
        # Walk only the newest slice of the tuning. Fetch words only after picking the calls.
        # As in the speech queue, missing encryption metadata is not a positive verdict.
        await rows.execute(
            f"""WITH tuning AS MATERIALIZED (
                SELECT id,t,event_key,recording_id,protocol_id,kind,seconds,encrypted,fields,freq_hz
                FROM {events} WHERE freq_hz=%(hz)s AND kind<>'frame' ORDER BY t DESC LIMIT 128
            ), recent AS MATERIALIZED (
                SELECT e.*,r.uid,r.path,c.mp3,({content.ENCRYPTED} OR c.restricted
                    OR c.observed_encrypted IS TRUE
                    OR coalesce(e.fields->'encrypted'='true'::jsonb,false)) AS withheld,
                    {content.SHORT_CALL} AS too_short
                FROM tuning e JOIN call c ON c.event_id=e.id JOIN protocol p ON p.id=e.protocol_id
                JOIN recording r ON r.id=e.recording_id WHERE p.name=%(mode)s AND e.kind='call'
                ORDER BY e.t DESC,e.event_key DESC,r.uid DESC LIMIT 5
            ) SELECT e.*,d.text FROM recent e LEFT JOIN document d
                ON d.event_id=e.id AND d.part='transcript' AND NOT e.withheld
                AND e.too_short IS NOT TRUE ORDER BY e.t DESC,e.event_key DESC,e.uid DESC""".encode(),
            {
                "hz": int(hz),
                "mode": subject.network,
                **content.SHORT_PARAMS,
            },
        )
        calls = []
        async for row in rows:
            text = content.words(row, row["text"])
            calls.append(
                {
                    "key": row["event_key"],
                    "recording": row["uid"].hex,
                    "t": stamp(row["t"]),
                    "freq_hz": row["freq_hz"],
                    "withheld": row["withheld"],
                    "text": (text[:320] + "…" if len(text) > 320 else text) if text else None,
                }
            )
    return JSONResponse({"calls": calls})


async def refuse(request: Request) -> JSONResponse:
    """Refuse an explicit batch of still-open candidates, or leave them all alone if one is stale."""
    asked = await body(request)
    raw = asked.get("ids")
    if set(asked) != {"ids"} or not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_REVIEW:
        raise Problem("bad_candidates", f"Choose 1 to {_MAX_REVIEW} open candidates.")
    chosen: set[UUID] = {_uuid(value) for value in raw}
    if len(chosen) != len(raw):
        raise Problem("bad_candidates", "Choose each candidate only once.")
    async with tables(request.app.state.db.edit()) as conn:
        await store.lock(conn)
        rows = await conn.execute(
            "SELECT subject,fingerprint FROM viewer.open_candidate WHERE id=ANY(%s)",
            (list(chosen),),
        )
        found = await rows.fetchall()
        if len(found) != len(chosen):
            raise _stale()
        saved = await match.names(conn, [subject for subject, _ in found])
        if any(match.named_subject(saved, subject) for subject, _ in found):
            raise _stale()
        await conn.execute(
            "INSERT INTO viewer.name_refusal SELECT DISTINCT unnest(%s::text[])",
            ([fingerprint for _, fingerprint in found],),
        )
    return JSONResponse({"refused": len(chosen)})


async def decide(request: Request) -> JSONResponse:
    """Refuse this evidence or save the proposed or edited name as a guarded hand edit."""
    asked = await body(request)
    action = asked.get("action")
    if action not in ("accept", "refuse") or asked.keys() - (
        {"action", "value"} if action == "accept" else {"action"}
    ):
        raise Problem("bad_action", "Accept or refuse one suggestion.")
    async with tables(request.app.state.db.edit()) as conn:
        await store.lock(conn)
        row = await (
            await conn.execute(
                "SELECT subject,fingerprint,proposal FROM viewer.open_candidate WHERE id=%s",
                (request.path_params["id"],),
            )
        ).fetchone()
        if row is None:
            raise _stale()
        subject, fingerprint, proposal = row
        if action == "refuse":
            if match.named_subject(await match.names(conn, [subject]), subject):
                raise _stale()
            await conn.execute("INSERT INTO viewer.name_refusal VALUES(%s)", (fingerprint,))
            return JSONResponse({"refused": True})
        if proposal["context_only"]:
            raise Problem("context_only", "This is background information only.")
        value = asked.get("value", proposal["name"])
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 120
            or not value.isprintable()
        ):
            raise Problem("bad_name", "Give a name of up to 120 characters.")
        change = await store.save(conn, store.Edit("name", value, subject), [None], was=None)
        return JSONResponse(await store.details(conn, change))


routes = [
    Route("/edits/suggestions", suggestions),
    Route("/edits/suggestions/overview", overview),
    Route("/edits/suggestions/preview", preview),
    Route("/edits/suggestions/refuse", refuse, methods=["POST"]),
    Route("/edits/suggestions/{id:uuid}", decide, methods=["POST"]),
]
