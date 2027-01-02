"""Channel summaries and the stable identity keys for each recording."""

from __future__ import annotations

from typing import LiteralString

from psycopg import AsyncConnection

from airsweeper.viewer import refresh

CHANNELS, PARTIES = "channels", "parties"
_COUNTS: LiteralString = """(SELECT recording_id,date_trunc('hour',t) AS hour,freq_hz,
    coalesce(protocol_id,0) AS protocol_id,kind,encrypted,checked,count(*) AS events,
    min(t) AS first_t,max(t) AS last_t,max(snr_db) AS best_snr_db
    FROM radio.event GROUP BY 1,2,3,4,5,6,7)"""


async def activity(conn: AsyncConnection) -> LiteralString:
    """The loader's counts by recording and hour. A copy made by "listen sync" has to count."""
    if await refresh.existing(conn, "radio.recording_activity"):
        return "radio.recording_activity"
    return _COUNTS


@refresh.whole(CHANNELS)
async def _channels(conn: AsyncConnection) -> None:
    await conn.execute(
        f"""WITH now AS MATERIALIZED (SELECT a.freq_hz,coalesce(p.name,'') AS protocol,
                a.kind::text AS kind,sum(a.events)::bigint AS events,min(a.first_t) AS first_t,
                max(a.last_t) AS last_t,max(a.best_snr_db) AS best_snr_db
            FROM {await activity(conn)} a LEFT JOIN radio.protocol p ON p.id=a.protocol_id
            GROUP BY 1,2,3),
        gone AS (DELETE FROM viewer_derived.channel c WHERE NOT EXISTS(SELECT FROM now n
            WHERE n.freq_hz=c.freq_hz AND n.protocol=c.protocol AND n.kind=c.kind))
        INSERT INTO viewer_derived.channel AS c SELECT * FROM now
        ON CONFLICT(freq_hz,protocol,kind) DO UPDATE SET events=excluded.events,
            first_t=excluded.first_t,last_t=excluded.last_t,best_snr_db=excluded.best_snr_db
        WHERE (c.events,c.first_t,c.last_t,c.best_snr_db) IS DISTINCT FROM
            (excluded.events,excluded.first_t,excluded.last_t,excluded.best_snr_db)"""
    )


# The items of the recording are read first, and then the names of each. As a plain join, PostgreSQL
# can start from the few identities and go through every item that they ever had, or read all links.
def people(what: LiteralString = "NULL::text") -> LiteralString:
    """One row per item and public identity, combining networks for the hourly summaries."""
    return f"""heard AS MATERIALIZED (SELECT e.id,date_trunc('hour',e.t) AS hour,e.t,
    e.kind::text AS kind,{what} AS what,x.role,x.party_id FROM radio.event e CROSS JOIN LATERAL
        (SELECT role,party_id FROM radio.event_party WHERE event_id=e.id OFFSET 0) x
    WHERE e.recording_id=(SELECT id FROM radio.recording WHERE uid=%(recording)s)),
    known AS MATERIALIZED (SELECT h.party_id,i.id,p.scheme
    FROM (SELECT DISTINCT party_id FROM heard) h
    CROSS JOIN LATERAL (SELECT scheme,value FROM radio.party WHERE id=h.party_id OFFSET 0) p
    CROSS JOIN LATERAL (SELECT id FROM viewer_derived.identity
        WHERE scheme=p.scheme AND value=p.value AND network='' OFFSET 0) i),
    people AS MATERIALIZED (SELECT h.id,h.hour,h.t,h.kind,h.what,i.id AS identity,i.scheme,
        array_agg(DISTINCT h.role ORDER BY h.role) AS roles
        FROM heard h JOIN known i USING(party_id) GROUP BY 1,2,3,4,5,6,7)"""
