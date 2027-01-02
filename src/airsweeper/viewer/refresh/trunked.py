"""Count trunked activity by recording, keeping the times for cuts through an hour."""

from typing import LiteralString
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from airsweeper.harvest.copies import CARRIER
from airsweeper.viewer import paging, refresh
from airsweeper.viewer.refresh.identities import WHAT

STEP = "trunked"
TOTALS = "trunked-totals-v2"
PREVIOUS = "trunked-totals"
# The voice and packet readers can give the same system different protocol names.
SYSTEMS = {
    "DMR": (
        "dmr",
        "dmr-lrrp",
        "dmr-tier3",
        "dmr-gps",
        "dmr-udt",
        "dmr-lip",
        "dmr-hytera",
        "dmr-locn",
    ),
    "dPMR": ("dpmr", "dpmr-data", "dpmr-radio"),
    "NXDN": ("nxdn", "nxdn-data", "nxdn48", "nxdn96"),
    "TETRA": ("tetra", "tetra-data"),
    "MPT 1327": ("mpt", "mpt1327"),
    "P25": ("p25", "p25p1", "p25p2", "p25-data", "p25-control"),
    "EDACS": ("edacs", "provoice"),
    "SmartNet": ("smartnet",),
}
PROTOCOLS = {protocol: system for system, protocols in SYSTEMS.items() for protocol in protocols}
# Voice calls keep the stored mode in their identity schemes too.
GROUP: LiteralString = """p.scheme IN ('dmr-group','nxdn-group','nxdn48-group','nxdn96-group',
    'p25-group','tetra-group','mpt-group','idas-group','edacs-group','smartnet-group')"""
RADIO: LiteralString = """p.scheme IN ('dmr-radio','nxdn-radio','nxdn48-radio','nxdn96-radio',
    'p25-radio','tetra-ssi','tetra-tsi','mpt-radio','idas-radio','edacs-radio','smartnet-radio',
    'dpmr-radio')"""
WHO: LiteralString = f"({GROUP} OR {RADIO})"
SEND: LiteralString = f"x.role IN ('sender','source') AND {RADIO}"
_DESTINATION: LiteralString = "x.role IN ('receiver','destination','group')"
SMARTNET: LiteralString = "e.protocol_id=(SELECT id FROM protocol WHERE name='smartnet')"


def field(name: LiteralString) -> LiteralString:
    return f"coalesce(e.fields#>>'{{decoded,{name}}}',e.fields->>'{name}')"


def control(name: LiteralString, monthly: bool) -> LiteralString:
    """Read a typed control value with the partition key and row id, not a JSON scan."""
    if not monthly:
        return "NULL"
    return f'''(SELECT f."{name}" FROM radio.frame f
        WHERE e.kind='frame' AND f.t=e.t AND f.id=e.id)'''


def slot(monthly: bool) -> LiteralString:
    physical = control("slot", monthly)
    return f"coalesce((SELECT slot::text FROM call WHERE event_id=e.id),{physical}::text,{field('slot')})"


def grant(monthly: bool) -> LiteralString:
    legacy = f"""(e.frame_type='GTC' OR {field("grant")} IS NOT NULL OR {field("grants")} IS NOT NULL OR
        (e.frame_type='tsbk' AND {field("manufacturer")}='0' AND {field("opcode")} IN ('0','2','3','4')) OR
        concat_ws(' ',e.frame_type,{field("service")},{field("message")}) ~* '\\mgrant\\M')"""
    return f"(e.kind='frame' AND coalesce({control('grant', monthly)}::boolean,{legacy},false))"


def activity(monthly: bool) -> LiteralString:
    # Registration, status and position follow the identity reader.
    return f"CASE WHEN {grant(monthly)} THEN 'grant' ELSE {WHAT} END"


def receive(monthly: bool) -> LiteralString:
    # The checked second word names the grantee. A lone OSW address has no direction,
    # and the reader does not attach the first word's address as a sender.
    return f"""({_DESTINATION} OR (x.role='address' AND p.scheme IN ('smartnet-group','smartnet-radio')
        AND {SMARTNET} AND {grant(monthly)}))"""


# A partial frame is neither a grant nor a competing tuning of one.
_ELIGIBLE: LiteralString = "e.fields->'partial_decode' IS NULL"


def one(where: LiteralString, *, candidate: LiteralString | None = None) -> LiteralString:
    """Choose the lowest matching tuning across the whole list, even across page boundaries.

    Both readings must meet the same filters and any frozen import marker. The decoder
    can place the sync a few samples apart. OFFSET 0 keeps the probe on the time index.
    Adding zero keeps it off the indexes by recording and frequency. PostgreSQL would read
    every frame of a large recording for each of its frames.
    """
    other = f"({where}) AND {_ELIGIBLE}"
    return f"({candidate or where}) AND {_ELIGIBLE} AND {_winner(other)}"


def _winner(where: LiteralString) -> LiteralString:
    return f"""(e.kind<>'frame' OR NOT EXISTS (
    SELECT FROM (SELECT * FROM event e WHERE {where}) o
    WHERE o.recording_id+0=e.recording_id AND o.protocol_id=e.protocol_id
    AND o.kind='frame' AND o.t BETWEEN e.t-interval '0.5 ms' AND e.t+interval '0.5 ms'
    AND o.freq_hz+0<e.freq_hz AND o.freq_hz+0>e.freq_hz-{CARRIER}
    AND o.frame_type IS NOT DISTINCT FROM e.frame_type AND o.encrypted=e.encrypted AND o.checked=e.checked
    AND coalesce(o.fields#>>'{{decoded,slot}}',o.fields->>'slot') IS NOT DISTINCT FROM
        coalesce(e.fields#>>'{{decoded,slot}}',e.fields->>'slot')
    AND (length(e.raw)>0 AND o.raw=e.raw OR e.raw IS NULL AND o.raw IS NULL
         AND o.t=e.t AND o.fields->'decoded'=e.fields->'decoded') OFFSET 0))"""


# A representative party keeps the compact hourly format. Resolve direction only
# after combining all of a public identity's roles on this particular item.
def people(monthly: bool, *, scoped: bool = False) -> LiteralString:
    group = "p.id" if scoped else "p.scheme,p.value"
    return f"""SELECT (SELECT array_agg(DISTINCT x.party_id ORDER BY x.party_id)
            FROM event_party x JOIN party p ON p.id=x.party_id
            WHERE x.event_id=e.id AND {WHO}) AS who,
        CASE WHEN count(*) FILTER (WHERE sends)=1 THEN min(person) FILTER (WHERE sends) END AS sender,
        CASE WHEN count(*) FILTER (WHERE receives)=1 THEN min(person) FILTER (WHERE receives) END AS recipient
        FROM (SELECT min(x.party_id) AS person,bool_or({SEND}) AS sends,bool_or({receive(monthly)}) AS receives
            FROM event_party x JOIN party p ON p.id=x.party_id
            WHERE x.event_id=e.id AND {WHO} GROUP BY {group}) named"""


def _stable(monthly: bool) -> LiteralString:
    # Stored summaries use the stable public id rather than a network's local party number.
    target = receive(monthly)
    return f"""SELECT array_agg(DISTINCT i.id ORDER BY i.id) AS who,
        CASE WHEN count(DISTINCT (u.scheme,u.value)) FILTER (WHERE {SEND})=1
            THEN min(u.id) FILTER (WHERE {SEND}) END AS sender,
        CASE WHEN count(DISTINCT (u.scheme,u.value)) FILTER (WHERE {target})=1
            THEN min(u.id) FILTER (WHERE {target}) END AS recipient
        FROM event_party x JOIN party p ON p.id=x.party_id
        JOIN viewer_derived.identity i USING(scheme,value,network)
        JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value AND u.network=''
        WHERE x.event_id=e.id AND {WHO}"""


@refresh.step(STEP)
async def rebuild(conn: AsyncConnection, recording: UUID) -> None:
    """Replace the counts with the same load that supplied the identity links."""
    await conn.execute("DELETE FROM viewer_derived.trunked_hour WHERE recording=%s", (recording,))
    monthly = await paging.monthly(conn)
    # Mark the whole protocol in this recording when any tuning was left out.
    # Even a time cut can favour another copy just across the hour boundary.
    await conn.execute(
        f"""INSERT INTO viewer_derived.trunked_hour
        WITH candidates AS (
            SELECT e.*, {_winner(_ELIGIBLE)} AS kept FROM event e
            WHERE e.recording_id=(SELECT id FROM recording WHERE uid=%(recording)s) AND {_ELIGIBLE}
            AND e.kind IN ('frame','call','message') AND e.protocol_id IN
                (SELECT id FROM protocol WHERE name=ANY(%(protocols)s)) OFFSET 0
        ), ranked AS (
            SELECT *,bool_or(NOT kept) OVER (PARTITION BY protocol_id) AS has_copies FROM candidates
        )
        SELECT %(recording)s::uuid,date_trunc('hour',e.t),e.protocol_id,e.freq_hz,e.kind::text,
            e.encrypted,e.frame_type,{activity(monthly)},{slot(monthly)},p.who,p.sender,p.recipient,
            count(*),min(e.t),max(e.t),array_agg(e.t),e.has_copies
        FROM ranked e CROSS JOIN LATERAL ({_stable(monthly)}) p WHERE e.kept
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,e.has_copies""".encode(),
        {"recording": recording, "protocols": list(PROTOCOLS)},
    )


@refresh.step(TOTALS, depends=(STEP,))
async def totals(conn: AsyncConnection, recording: UUID) -> None:
    """Fold the same winning copies into whole-recording totals, including on upgrade."""
    await conn.execute("DELETE FROM viewer_derived.trunked_total WHERE recording=%s", (recording,))
    await conn.execute(
        "DELETE FROM viewer_derived.loaded WHERE step=%s AND recording=%s",
        (PREVIOUS, recording),
    )
    # Project each distinct identity once. Do not multiply channel counts by
    # the number of identities, or discard anonymous events.
    await conn.execute(
        """WITH hours AS MATERIALIZED (
            SELECT h.*, %s::jsonb->>p.name AS system FROM viewer_derived.trunked_hour h
            JOIN protocol p ON p.id=h.protocol_id WHERE recording=%s)
        INSERT INTO viewer_derived.trunked_total
        SELECT recording,'channel',kind,sum(n),min(first_t),max(last_t),freq_hz,system,
            NULL::bigint,encrypted,NULL::bigint,NULL::bigint,NULL::text,NULL::text
            FROM hours GROUP BY recording,kind,freq_hz,system,encrypted
        UNION ALL SELECT recording,'party',kind,sum(n),min(first_t),max(last_t),NULL,NULL,
            y.party_id,encrypted,NULL,NULL,NULL,NULL
            FROM hours CROSS JOIN LATERAL (
                SELECT DISTINCT coalesce(u.id,i.id) AS party_id
                FROM unnest(hours.who) x(party_id)
                JOIN viewer_derived.identity i ON i.id=x.party_id
                LEFT JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value
                    AND u.network=''
            ) y GROUP BY recording,kind,y.party_id,encrypted
        UNION ALL SELECT recording,'pair',kind,sum(n),min(first_t),max(last_t),NULL,NULL,
            NULL,NULL,sender,recipient,NULL,NULL
            FROM hours WHERE sender<>recipient GROUP BY recording,kind,sender,recipient
        UNION ALL SELECT recording,'activity',kind,sum(n),NULL,NULL,NULL,NULL,
            NULL,NULL,NULL,NULL,frame_type,activity FROM hours GROUP BY recording,kind,frame_type,activity""",
        (Jsonb(PROTOCOLS), recording),
    )


@refresh.whole("retired-trunked-totals")
async def _retired(conn: AsyncConnection) -> None:
    """Drop totals of recordings removed just before upgrading the worker."""
    await conn.execute(
        """WITH retired AS (
        DELETE FROM viewer_derived.loaded l WHERE step=%s
        AND NOT EXISTS (SELECT FROM radio.recording r WHERE r.uid=l.recording)
        RETURNING recording)
        DELETE FROM viewer_derived.trunked_total t USING retired WHERE t.recording=retired.recording""",
        (PREVIOUS,),
    )
