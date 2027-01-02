"""One row for each item that is worth finding by words, with the owner's tags, names and notes.

Checked frames with a decoded label can be found by it. Routine frames and unidentified signals
have a row only while they carry an edit.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import LiteralString
from uuid import UUID

from psycopg import AsyncConnection

from airsweeper.harvest.copies import CARRIER
from airsweeper.viewer import content, jobs, refresh
from airsweeper.viewer.db import Database
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.ids import Identity
from airsweeper.viewer.refresh import receptions

STEP = "search"
_EDITS = "edits"  # its row in "refreshed"
BATCH = 20_000  # rows that get a new name in one transaction
Place = tuple[UUID, UUID]  # the recording and the short key of an item

# Carry the columns we need through the union. Looking each id up again in the monthly
# event view can scan the entire non-frame history once per search result.
_EVENT: LiteralString = """e.id,e.recording_id,e.uid,e.t,e.freq_hz,e.kind,e.protocol_id,e.checked,
    e.encrypted,e.fields,e.seconds,e.event_key"""
_EDITED: LiteralString = f"""SELECT {_EVENT} FROM viewer.item v JOIN radio.recording r ON r.uid=v.recording
    JOIN radio.event e ON e.recording_id=r.id AND e.uid=left(v.key,32)::uuid AND e.event_key=v.key
    WHERE EXISTS(SELECT FROM viewer.edit d WHERE d.item=v.id)"""
_WORTH: LiteralString = f"""SELECT {_EVENT} FROM radio.recording r JOIN radio.event e ON e.recording_id=r.id
    LEFT JOIN radio.protocol p ON p.id=e.protocol_id
    WHERE (e.kind IN ('message','call') OR e.kind='signal' AND p.name<>'unknown')"""
# A label must describe the transmission's subject, not a routine control word or counter.
_LABEL_KEYS: tuple[tuple[tuple[LiteralString, ...], LiteralString], ...] = (
    (("ads-b", "mode-s", "uat"), "callsign"),
    (("acars", "vdl2"), "callsign flight flight_id registration"),
    (
        ("inmarsat-aero-600", "inmarsat-aero-1200", "inmarsat-aero-10500", "inmarsat-aero-8400"),
        "registration aircraft_address flight ground_station",
    ),
    (("ais",), "callsign vessel_name"),
    (
        ("lrpt", "hrpt", "orbcomm", "inmarsat-c", "iridium", "sat-telemetry"),
        "satellite station mes_id_hex address_hex",
    ),
    (("rds", "nav-ident", "navtex"), "station"),
    (("dab",), "station ensemble_label"),
)


def _quoted(names: Collection[LiteralString]) -> LiteralString:
    return ",".join(f"'{name}'" for name in names)


_LABEL_PROTOCOLS = _quoted(tuple(name for names, _ in _LABEL_KEYS for name in names))
_LABEL_CASE = " ".join(
    f"WHEN p.name IN ({_quoted(names)}) THEN '{keys}'" for names, keys in _LABEL_KEYS
)
_FIELD_VALUES: LiteralString = """CROSS JOIN LATERAL (
    SELECT coalesce(e.fields,'{}')||CASE jsonb_typeof(e.fields->'decoded')
        WHEN 'object' THEN e.fields->'decoded' ELSE '{}' END AS v) f"""
FRAME_PLACE_HIDDEN: LiteralString = f"""(e.fields->'partial_decode' IS NOT NULL
    OR coalesce({content.MARKED},false) OR coalesce(e.fields @> '{{"decoded":{{"encrypted":true}}}}',false))"""
_FRAME_LABELS: LiteralString = f"""LEFT JOIN LATERAL (
    SELECT string_agg(label,' ' ORDER BY key) AS words
    FROM unnest(string_to_array(CASE {_LABEL_CASE} END,' ')) AS k(key)
    CROSS JOIN LATERAL (SELECT btrim(f.v->>k.key) AS label) s
    WHERE e.kind='frame' AND e.checked='passed' AND NOT {FRAME_PLACE_HIDDEN}
        AND jsonb_typeof(f.v->k.key)='string' AND length(label) BETWEEN 1 AND 128) labels ON true"""
_LABELLED: LiteralString = f"""SELECT {_EVENT} FROM radio.recording r JOIN radio.event e ON e.recording_id=r.id
    JOIN radio.protocol p ON p.id=e.protocol_id {_FIELD_VALUES} {_FRAME_LABELS}
    WHERE e.kind='frame' AND p.name IN ({_LABEL_PROTOCOLS}) AND labels.words IS NOT NULL"""
# The search predicate checks the live frame too, in case an edit or a new load replaced its row.
LABELLED_FRAME: LiteralString = f"""EXISTS(SELECT FROM radio.protocol p {_FIELD_VALUES} {_FRAME_LABELS}
    WHERE p.id=e.protocol_id AND p.name IN ({_LABEL_PROTOCOLS}) AND labels.words IS NOT NULL)"""
# A scalar id lets PostgreSQL restrict each branch of the view before the joins.
_HERE: LiteralString = "e.recording_id=(SELECT id FROM radio.recording WHERE uid=%(recording)s)"
_HEARD: LiteralString = """(SELECT string_agg(concat(d.part,d.text_hash),',' ORDER BY d.part)
    FROM radio.document d WHERE d.event_id=e.id AND d.part<>'message')"""
_ROWS: LiteralString = """INSERT INTO viewer_derived.search_item(recording,uid,event,t,freq_hz,kind,protocol,
        checked,encrypted,who,text,transcript,identities,names,tags,note,title,place,heard)
    SELECT r.uid,e.uid,e.id,e.t,e.freq_hz,e.kind::text,coalesce(p.name,''),e.checked::text,{encrypted},
        coalesce(w.ids,'{}'),(SELECT d.text FROM radio.document d
            WHERE d.event_id=e.id AND d.part='message' AND NOT {encrypted}),
        CASE WHEN NOT {encrypted} AND ({short}) IS NOT TRUE THEN {said} END,
        coalesce(w.found,'{}'),coalesce(w.names,'{}'),
        ARRAY(SELECT DISTINCT g.name FROM viewer.item_tag g
            WHERE g.key=e.event_key AND g.recording=r.uid ORDER BY 1),
        (SELECT n.text FROM viewer.note n WHERE n.key=e.event_key AND n.recording=r.uid),
        concat_ws(' ',p.title,p.name,nullif(p.family,p.name)),
        CASE WHEN e.fields->'partial_decode' IS NULL AND (e.kind<>'frame' OR NOT {frame_hidden}) THEN
            nullif(concat_ws(' ',f.v->>'place',f.v->>'area',
                CASE WHEN f.v->>'station' IS DISTINCT FROM labels.words THEN f.v->>'station' END,
                f.v->>'locator',labels.words),'') END,
        {heard}
    FROM wanted e JOIN radio.recording r ON r.id=e.recording_id
    LEFT JOIN radio.protocol p ON p.id=e.protocol_id LEFT JOIN radio.call c ON c.event_id=e.id
    {fields} {labels}
    LEFT JOIN LATERAL (SELECT array_agg(DISTINCT coalesce(u.id,i.id) ORDER BY coalesce(u.id,i.id)) AS ids,
            array_agg(DISTINCT i.value ORDER BY i.value) AS found,
            array_agg(DISTINCT coalesce(i.name,u.name) ORDER BY coalesce(i.name,u.name))
                FILTER (WHERE coalesce(i.name,u.name) IS NOT NULL) AS names
        FROM (SELECT DISTINCT q.scheme,q.value,q.network FROM radio.event_party x
            JOIN radio.party q ON q.id=x.party_id WHERE x.event_id=e.id) people
        JOIN viewer_derived.identity i USING(scheme,value,network)
        LEFT JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value
            AND u.network='') w ON true"""
# Only what was said. The loader's joined text also has a heading and the name of each model, and a
# word of those would match every call. A joined text without its models comes from an older load.
_JOINED: LiteralString = r"""(SELECT string_agg(CASE WHEN d.text LIKE 'automatic, may contain mistakes'||chr(10)||'%%'
        THEN regexp_replace(substr(d.text,strpos(d.text,chr(10))+1),'^[^()\n]+ \([^()\n]+\) ','','gn')
        ELSE d.text END,chr(10) ORDER BY d.part)
    FROM radio.document d WHERE d.event_id=e.id AND d.part<>'message')"""
_SAID: LiteralString = f"""coalesce((SELECT string_agg(h.text,chr(10) ORDER BY h.priority,h.model)
    FROM radio.transcript h WHERE h.event_key=e.event_key AND h.state='done'),{_JOINED})"""


async def _insert(conn: AsyncConnection) -> LiteralString:
    """The statement that makes rows. An older search copy has no transcripts by model."""
    by_model = await refresh.existing(conn, "radio.transcript")
    said = _SAID if by_model else _JOINED
    rows = _ROWS.replace("{encrypted}", content.ENCRYPTED).replace("{short}", content.SHORT_CALL)
    return (
        rows.replace("{heard}", _HEARD)
        .replace("{said}", said)
        .replace("{fields}", _FIELD_VALUES)
        .replace("{labels}", _FRAME_LABELS)
        .replace("{frame_hidden}", FRAME_PLACE_HIDDEN)
    )


@refresh.step(STEP)
async def _recording(conn: AsyncConnection, recording: UUID) -> None:
    await refresh.hold_search(conn)
    if await _restored(conn):
        await edits(conn)  # or the new rows would get names that are no longer there
    await conn.execute("DELETE FROM viewer_derived.search_item WHERE recording=%s", (recording,))
    await conn.execute(
        f"""WITH wanted AS MATERIALIZED ({_WORTH} AND {_HERE}
            UNION {_LABELLED} AND {_HERE}
            UNION {_EDITED} AND {_HERE} AND v.recording=%(recording)s) {await _insert(conn)}""",
        {"recording": recording} | content.SHORT_PARAMS,
    )


async def _items(conn: AsyncConnection, places: Collection[Place]) -> None:
    """Make the rows of these items again."""
    if not places:
        return
    values = {"recordings": [one for one, _ in places], "uids": [uid for _, uid in places]}
    given: LiteralString = (
        "(SELECT * FROM unnest(%(recordings)s::uuid[],%(uids)s::uuid[]) g(recording,uid)) g"
    )
    await conn.execute(
        f"""DELETE FROM viewer_derived.search_item s USING {given}
        WHERE s.recording=g.recording AND s.uid=g.uid""",
        values,
    )
    # For one edit, give both branches the exact key instead of joining all history.
    if len(places) == 1:
        recording, uid = next(iter(places))
        where: LiteralString = f"{_HERE} AND e.uid=%(uid)s"
        keys = {"recording": recording, "uid": uid}
    else:
        # The UID list restricts the event view before the join. Still check each
        # pair: a short key in one recording need not be unique across recordings.
        where = f"""e.uid=ANY(%(uids)s::uuid[])
            AND (r.uid,e.uid) IN (SELECT recording,uid FROM {given})"""
        keys = values
    await conn.execute(
        f"""WITH wanted AS MATERIALIZED (
            {_WORTH} AND {where} UNION {_LABELLED} AND {where}
            UNION {_EDITED} AND {where}) {await _insert(conn)}""",
        keys | content.SHORT_PARAMS,
    )
    # A recording that no refresh has read must be known too, or its rows would outlive it.
    await conn.execute(
        """INSERT INTO viewer_derived.loaded(step,recording) SELECT DISTINCT %(step)s,recording
        FROM viewer_derived.search_item WHERE recording=ANY(%(recordings)s)
        ON CONFLICT DO NOTHING""",
        {"step": STEP, **values},
    )


# Identifies the attempts whose items were read. A restore can bring back another one with the same
# number, but not with the same time.
_ATTEMPTS: LiteralString = """(SELECT string_agg(concat_ws('|',a.id,extract(epoch FROM a.at)),',' ORDER BY a.id)
    FROM viewer.attempt a JOIN viewer_derived.attempt_seen USING(id))"""


async def _restored(conn: AsyncConnection) -> bool:
    """Whether the history is not the one that the rows were made from, as after a restore."""
    row = await (
        await conn.execute(
            f"""SELECT s.change>0 AND NOT EXISTS(SELECT FROM viewer.change c
                    JOIN viewer.change_set k ON k.seq=c.change_set
                    WHERE c.id=s.change AND k.id=s.change_set)
                OR {_ATTEMPTS} IS DISTINCT FROM
                    (SELECT stamp FROM viewer_derived.refreshed WHERE step=%s)
            FROM viewer_derived.edits_seen s""",
            (_EDITS,),
        )
    ).fetchone()
    return row == (True,)


async def edits(conn: AsyncConnection) -> None:
    """Bring the rows of items up to date that were edited since the last look.

    Every edit goes through edits/store.py, which writes a change or counts an attempt. Changes
    become visible in order of their numbers. What is new is read once, before the items and names,
    and only that is noted as seen. An edit that commits in between is thus found by the next look.
    """
    restored = await _restored(conn)
    if restored:
        await conn.execute("DELETE FROM viewer_derived.loaded WHERE step=%s", (STEP,))
        await conn.execute("DELETE FROM viewer_derived.attempt_seen")
        await conn.execute("UPDATE viewer_derived.edits_seen SET change=0,change_set=NULL")
        await conn.execute("DELETE FROM viewer_derived.search_item")
    last = await (
        await conn.execute(
            """SELECT change,(SELECT coalesce(max(id),0) FROM viewer.change)
            FROM viewer_derived.edits_seen"""
        )
    ).fetchone()
    assert last
    seen, newest = last
    attempts = await (
        await conn.execute(
            """SELECT a.id,a.changed,a.change_set FROM viewer.attempt a
            LEFT JOIN viewer_derived.attempt_seen s USING(id) WHERE s.changed IS DISTINCT FROM a.changed"""
        )
    ).fetchall()
    # A restored history can be empty, and the names of the old one must still go.
    if newest == seen and not attempts and not restored:
        return
    # An item that moved to another key has rows at both places.
    rows = await conn.execute(
        """WITH fresh AS (SELECT * FROM viewer.change WHERE id>%s OR change_set=ANY(%s))
        SELECT i.recording,left(i.key,32)::uuid FROM fresh f JOIN viewer.item i ON i.id=f.item
        UNION SELECT (v->>'recording')::uuid,left(v->>'key',32)::uuid
        FROM fresh f CROSS JOIN LATERAL (VALUES(f.before),(f.after)) side(v) WHERE f.kind='link'""",
        (seen, [change_set for _, _, change_set in attempts]),
    )
    await _items(conn, await rows.fetchall())
    await _names(conn)
    await conn.execute(
        """INSERT INTO viewer_derived.attempt_seen SELECT * FROM unnest(%s::bigint[],%s::bigint[])
        ON CONFLICT(id) DO UPDATE SET changed=excluded.changed""",
        ([number for number, _, _ in attempts], [changed for _, changed, _ in attempts]),
    )
    await conn.execute(
        f"""INSERT INTO viewer_derived.refreshed(step,stamp,at) VALUES(%s,{_ATTEMPTS},now())
        ON CONFLICT(step) DO UPDATE SET stamp=excluded.stamp,at=excluded.at""",
        (_EDITS,),
    )
    await conn.execute(
        """UPDATE viewer_derived.edits_seen SET change=%(newest)s,change_set=(SELECT k.id
            FROM viewer.change c JOIN viewer.change_set k ON k.seq=c.change_set WHERE c.id=%(newest)s)""",
        {"newest": newest},
    )


async def _names(conn: AsyncConnection) -> None:
    """Copy the owner's names, and note which rows still have to follow."""
    given = {}
    for text, name in await (
        await conn.execute("SELECT identity,name FROM viewer.name ORDER BY at")
    ).fetchall():
        try:
            who = Identity.parse(text)
        except Problem:
            continue
        given[who.scheme, who.value, who.network] = name
    values = {
        "schemes": [scheme for scheme, _, _ in given],
        "values": [value for _, value, _ in given],
        "networks": [network for _, _, network in given],
        "names": list(given.values()),
    }
    await conn.execute(
        """INSERT INTO viewer_derived.identity(scheme,value,network)
        SELECT * FROM unnest(%(schemes)s::text[],%(values)s::text[],%(networks)s::text[])
            g(scheme,value,network)
        WHERE NOT EXISTS(SELECT FROM viewer_derived.identity i
            WHERE i.scheme=g.scheme AND i.value=g.value AND i.network=g.network)
        ON CONFLICT DO NOTHING""",
        values,
    )
    await conn.execute(
        """UPDATE viewer_derived.identity i SET name=g.name,
            rename_below=(SELECT max(id)+1 FROM viewer_derived.search_item)
        FROM viewer_derived.identity o
        LEFT JOIN unnest(%(schemes)s::text[],%(values)s::text[],%(networks)s::text[],
            %(names)s::text[]) g(scheme,value,network,name)
            USING(scheme,value,network)
        WHERE i.id=o.id AND o.name IS DISTINCT FROM g.name""",
        values,
    )
    await conn.execute(
        """UPDATE viewer_derived.identity i
        SET rename_below=(SELECT max(id)+1 FROM viewer_derived.search_item)
        FROM unnest(%(schemes)s::text[],%(values)s::text[],%(networks)s::text[]) g(scheme,value,network)
        WHERE g.network='' AND i.network<>'' AND i.scheme=g.scheme AND i.value=g.value
            AND NOT EXISTS(SELECT FROM unnest(%(schemes)s::text[],%(values)s::text[],
                %(networks)s::text[]) s(scheme,value,network)
                WHERE s.scheme=i.scheme AND s.value=i.value AND s.network=i.network)""",
        values,
    )


async def rename(conn: AsyncConnection) -> bool:
    """Write one batch of new names, the latest rows first. Return whether there is more to do."""
    row = await (
        await conn.execute(
            """SELECT id,rename_below FROM viewer_derived.identity
            WHERE rename_below IS NOT NULL ORDER BY rename_below DESC,id LIMIT 1"""
        )
    ).fetchone()
    if not row:
        return False
    who, below = row
    done = await (
        await conn.execute(
            """WITH target AS (
                SELECT DISTINCT coalesce(u.id,i.id) AS id
                FROM viewer_derived.identity i
                LEFT JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value
                    AND u.network=''
                WHERE i.id=%(who)s),
            these AS (SELECT s.id FROM viewer_derived.search_item s JOIN target t ON s.who @> ARRAY[t.id]
                WHERE s.id<%(below)s ORDER BY s.id DESC LIMIT %(most)s),
            put AS (UPDATE viewer_derived.search_item s SET names=ARRAY(
                SELECT DISTINCT coalesce(i.name,u.name) FROM radio.event e
                JOIN radio.event_party x ON x.event_id=e.id
                JOIN radio.party p ON p.id=x.party_id
                JOIN viewer_derived.identity i ON i.scheme=p.scheme AND i.value=p.value
                    AND i.network=p.network
                LEFT JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value
                    AND u.network=''
                WHERE e.id=s.event AND coalesce(i.name,u.name) IS NOT NULL ORDER BY 1)
                FROM these WHERE s.id=these.id)
            SELECT count(*),min(id) FROM these""",
            {"who": who, "below": below, "most": BATCH},
        )
    ).fetchone()
    assert done
    await conn.execute(
        "UPDATE viewer_derived.identity SET rename_below=%s WHERE id=%s",
        (done[1] if done[0] == BATCH else None, who),
    )
    return True


@jobs.every(1)
async def _follow_edits(db: Database) -> None:
    more = True
    while more:
        async with refresh.writing(db) as conn:
            if not await refresh.ready(conn):
                return
            await refresh.hold_search(conn)
            await edits(conn)  # each time, so that a tag does not wait for all rows of a name
            more = await rename(conn)


@refresh.on_change
async def transcripts(db: Database) -> None:
    """A transcript can arrive, change or go without a new load of its recording."""
    refresh.discover()
    async with refresh.writing(db) as conn:
        if not await refresh.ready(conn):
            return
        await receptions.follow_transcripts(conn)
    async with db.read(60) as conn:
        if not await refresh.ready(conn):
            return
        rows = await conn.execute(
            f"""SELECT r.uid,e.uid FROM radio.call c CROSS JOIN LATERAL
                (SELECT * FROM radio.event WHERE id=c.event_id AND kind='call' OFFSET 0) e
            JOIN radio.recording r ON r.id=e.recording_id
            JOIN viewer_derived.search_item s ON s.recording=r.uid AND s.uid=e.uid
            WHERE s.heard IS DISTINCT FROM {_HEARD}
            OR (s.transcript IS NOT NULL AND {content.SHORT_CALL})""",
            content.SHORT_PARAMS,
        )
        changed = await rows.fetchall()
    # Making a row again reads the item anew, so it does not matter what happened in between.
    for start in range(0, len(changed), 1000):
        async with refresh.writing(db) as conn:
            if await refresh.ready(conn):
                # A reader must not stamp old words after this invalidation commits.
                await conn.execute("SELECT pg_advisory_xact_lock(%s)", (refresh._LOCK,))
                await refresh.hold_search(conn)
                batch = changed[start : start + 1000]
                await _items(conn, batch)
                # New words do not change the loader's stamp. Check only the affected recordings.
                await refresh.invalidate_readers(conn, STEP, list({rec for rec, _ in batch}))


# Compare the content, never just the time of a busy decoder window. A pager's event_index
# includes its page identity and ordinal. Older readers have the address and function only.
_TUNINGS = f"""SELECT array_agg(e.id ORDER BY quality),array_agg(e.uid ORDER BY quality),
        array_agg(e.freq_hz ORDER BY quality),e.kind::text
    FROM radio.event e JOIN radio.protocol p ON p.id=e.protocol_id
    LEFT JOIN LATERAL (SELECT text FROM radio.document WHERE e.kind='message' AND event_id=e.id
        AND part='message' OFFSET 0) d ON true
    CROSS JOIN LATERAL (SELECT coalesce(e.fields->'decoded',e.fields) AS v,
        ROW(e.checked<>'passed',e.checked='failed',-coalesce(e.snr_db,'-Infinity'),
            -coalesce(e.level_db,'-Infinity'),e.uid) AS quality) f
    WHERE e.recording_id=(SELECT id FROM radio.recording WHERE uid=%s)
        AND e.fields->'partial_decode' IS NULL AND NOT coalesce({content.MARKED},false)
        AND ((e.kind='message' AND (d.text IS NOT NULL OR v->>'address'<>''))
            OR (e.kind='frame' AND p.name IN ('pocsag','flex') AND v->>'address'<>'')
            OR (e.kind='frame' AND p.name='pocsag-512-batch')
            OR (e.kind='frame' AND p.name IN ('dmr','dmr-data') AND v->>'payload_state'='incomplete')
            OR (e.kind='signal' AND p.name<>'unknown'))
    GROUP BY e.kind,e.protocol_id,e.t,e.frame_type,d.text,e.raw,
        -- Failed or disputed pages keep the address but have no confirmed party.
        CASE WHEN p.name='pocsag' AND v->>'address'<>'' THEN v->'text' ELSE e.fields->'parties' END,
        e.fields->'event_index',v->'address',v->'function',v->'speed',v->'service',v->'slot',
        CASE WHEN e.kind='frame' AND p.name NOT IN ('pocsag','flex') THEN v WHEN e.kind='signal' THEN e.fields->'facts' END
    HAVING count(*)>1"""


@refresh.step("tunings")
async def _tunings(conn: AsyncConnection, recording: UUID) -> None:
    """Rank the other tunings of each transmission. Calls already have live copy links."""
    await conn.execute("DELETE FROM viewer_derived.tuning WHERE recording=%s", (recording,))
    rows = await conn.execute(_TUNINGS.encode(), (recording,))
    groups: list[tuple[UUID, int, int, int, str]] = []
    async for events, keys, frequencies, kind in rows:
        # As for calls, compare with the best, never chain across to the next channel.
        left = list(range(len(events)))
        while left:
            first = left[0]
            close = [i for i in left if abs(frequencies[i] - frequencies[first]) < CARRIER]
            left = [i for i in left if i not in close]
            if len(close) > 1 and len({frequencies[i] for i in close}) == len(close):
                groups.extend((keys[i], events[i], events[first], i, kind) for i in close)
    if groups:
        await conn.execute(
            """INSERT INTO viewer_derived.tuning SELECT %s,* FROM
                unnest(%s::uuid[],%s::bigint[],%s::bigint[],%s::int[],%s::text[])""",
            (recording, *map(list, zip(*groups, strict=True))),
        )
