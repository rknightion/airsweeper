"""Activity summaries, trunked radio, unknown signals, devices and packets."""

from airsweeper.viewer import content
from airsweeper.viewer.openapi.schema import (
    AFTER,
    KEY,
    MARKER,
    REC,
    SEARCH,
    UUID,
    B,
    I,
    N,
    S,
    T,
    arr,
    either,
    enum,
    nullable,
    obj,
    op,
    ref,
    required,
    response,
)

_STATE = {"refreshed": nullable(T), "loading": B}
_SPAN = {
    "from": T | {"description": "Inclusive start."},
    "to": T | {"description": "Exclusive end."},
}
_HOURS = {
    name: required(schema | {"description": schema["description"] + " Use a whole UTC hour."})
    for name, schema in _SPAN.items()
}
_LIMIT = I | {"minimum": 1, "default": 100, "description": "Capped at 1000 rows."}
_HZ = I | {"minimum": 0, "maximum": 999_999_999_999_999}
_WHO = S | {"description": "Public identity in scheme::value form. Leave the network empty."}
_OFFSET = I | {"minimum": 0, "maximum": 2_147_483_647, "default": 0}
_PEOPLE = {
    **_HOURS,
    "identity": S
    | {"description": "Identity as scheme:network:value; omit the network to combine networks."},
    "days": S | {"description": "Group by local day in this time zone, such as Europe/London."},
    "limit": _LIMIT,
    "offset": _OFFSET,
}
_WHEN = {"day": nullable(S | {"format": "date"}), "first": T, "last": T}
_IDENTITY = ref("SummaryIdentity")
_CHECK = enum("passed", "failed", "none")
_COUNTS = obj(
    **_STATE,
    events=I,
    encrypted=I,
    kinds=arr(obj(kind=S, events=I)),
    types=arr(obj(type=S, title=S, events=I)),
    receivers=arr(obj(receiver=nullable(S), events=I)),
    checks=arr(obj(checked=_CHECK, events=I)),
    hours=arr(obj(hour=T, kinds={"type": "object", "additionalProperties": I})),
    faint=obj(
        bursts=I,
        windows=I,
        hours=arr(obj(hour=T, receiver=nullable(S), bursts=I, windows=I)),
    ),
)
_CHANNEL = obj(
    freq_hz=I,
    events=I,
    first=T,
    last=T,
    types=arr(obj(type=S, kind=S, events=I)),
    tunings=arr(obj(freq_hz=I, type=S, events=I)),
    optional={
        "low_hz": I,
        "high_hz": I,
        "seconds": nullable(N),
        "recording": nullable(REC),
        "key": nullable(KEY),
        "channel_name": nullable(S),
        "suggestion": ref("NamePossibility"),
    },
)
_IDENTITY_USE = obj(**_WHEN, identity=_IDENTITY, events=I, uses=arr(obj(role=S, kind=S, events=I)))
_ENTITY_MEMBER = obj(
    id=S, scheme=S, value=S, name=nullable(S), network=nullable(S), optional={"stored": nullable(S)}
)
_PAIR = obj(**_WHEN, **{"from": _IDENTITY, "to": _IDENTITY}, events=I, calls=I)

_FIVE = {"minItems": 5, "maxItems": 5}
_CHANGE = {
    "increase": N,
    "samples": arr(obj(receptions=I, transmissions=I, seconds=N)) | _FIVE,
}
_CHANGED_ID = arr(
    obj(
        **_CHANGE,
        identity=obj(
            id=S,
            scheme=S,
            value=S,
            network=nullable(S),
            optional={"name": nullable(S), "stored": nullable(S)},
        ),
    )
)
_LOCAL_TIME = S | {"pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"}

_SYSTEM = enum("DMR", "dPMR", "NXDN", "TETRA", "MPT 1327", "P25", "EDACS", "SmartNet")
_TRUNKED = {
    **_SPAN,
    "before": S | {"description": "Exclusive upper cursor from the same marker."},
    "through": S | {"description": "Inclusive lower cursor from the same marker."},
    "system": _SYSTEM,
    "freq": I
    | {"minimum": 0, "maximum": 9_999_999_999_999, "description": "Exact frequency in Hz."},
    **dict.fromkeys(("group", "radio", "sender", "recipient"), _WHO),
    "activity": S | {"description": "Match an exact timeline breakdown label."},
    "talkgroup": S
    | {"description": "Exact group value or full identity. Do not combine with group."},
    **dict.fromkeys(
        ("slot", "network", "site", "opcode", "service", "colour", "frame", "manufacturer"), S
    ),
    "grant": enum("true", "false") | {"description": "Match frames by their grant classification."},
    "protection": S | {"description": "Match true or false as text."},
    "kind": enum("frame", "call", "message"),
}
_VIEW = enum("frames", "timeline") | {"default": "frames"}
_PERSON = ref("TrunkedPerson")
_EXACT = enum("exact", "at least")
_ARRIVALS = obj(count=I, state=_EXACT)
_PAGE = {"after": nullable(S), "marker": S, "searched_back_to": nullable(T)}
_TRUNKED_ITEM = obj(
    key=KEY,
    recording=REC,
    t=T,
    system=_SYSTEM,
    kind=S,
    freq_hz=I,
    frame_type=nullable(S),
    encrypted=B,
    protection=enum(*content.TIERS),
    header_only=B,
    slot=nullable(S),
    activity=S,
    optional={
        "key_source": nullable(S),
        "seconds": nullable(N),
        "audio": nullable(enum("stored", "not_stored", "encrypted", "left_out")),
        "snippet": nullable(S | {"maxLength": 160}),
        "possible_call": nullable(obj(key=KEY, freq_hz=I))
        | {
            "description": "Unique observed call in this recording within two seconds of a grant, matching unit, group and any granted slot. Not a confirmed link."
        },
        "grant_channel": nullable(I) | {"description": "Granted traffic channel number, not Hz."},
        "grant_slot": nullable(I)
        | {"description": "Granted traffic slot, not the signalling slot."},
        "protocol": S,
        "channel_name": nullable(S),
        "suggestion": ref("NamePossibility"),
        "opcode": nullable(S) | {"description": "Decoded signalling opcode or command."},
        "service": nullable(S) | {"description": "Decoded signalling service or service class."},
        "colour": nullable(S) | {"description": "Colour code, RAN or NAC value."},
        "network": nullable(S) | {"description": "Network, system, MCC/MNC or RAN/NAC value."},
        "site": nullable(S) | {"description": "Site, location area or site code."},
        "manufacturer": nullable(S) | {"description": "Manufacturer or protocol variant."},
        "detail": nullable(S)
        | {"description": "Compact summary of the decoded signalling fields."},
    },
    **{"from": arr(_PERSON), "to": arr(_PERSON)},
)
_NEIGHBOUR = obj(
    site=I,
    optional={
        **dict.fromkeys(
            (
                "network",
                "rest_slot",
                "channel",
                "carrier",
                "mcc",
                "mnc",
                "location_area",
                "frequency_hz",
            ),
            I,
        ),
        "model": S,
    },
)
_TRUNKED_SITE = obj(
    system=enum("DMR", "TETRA"),
    last_seen=T,
    control_hz=arr(I),
    rest_hz=arr(I),
    observed_hz=arr(I),
    neighbours=arr(_NEIGHBOUR),
    frames=arr(obj(type=S, key=KEY, recording=REC)),
    optional={
        **dict.fromkeys(("variant", "model"), S),
        **dict.fromkeys(
            (
                "network",
                "site",
                "system_code",
                "colour",
                "rest_slot",
                "mcc",
                "mnc",
                "location_area",
                "main_carrier",
            ),
            I,
        ),
        **dict.fromkeys(
            (
                "registration_required",
                "registration",
                "access_restricted",
                "air_interface_encryption",
            ),
            B,
        ),
        "access_codes": arr(I),
    },
)
_RANK = {"events": I, "first": T, "last": T}
_SUMMARY = {
    **_PAGE,
    "events": I,
    "count_state": _EXACT,
    "as_of": T,
    "optional": {"pending": I, "writable": B},
}
_TRUNKED_SUMMARY = either(
    obj(
        **_SUMMARY,
        frames=I,
        systems=I,
        channels=obj(rows=arr(ref("TrunkedChannel")), total=I),
        groups=obj(rows=arr(ref("TrunkedRadio")), total=I),
        handsets=obj(rows=arr(ref("TrunkedRadio")), total=I),
    ),
    obj(**_SUMMARY, breakdown=arr(obj(label=S, events=I))),
    obj(
        **_SUMMARY,
        rows=arr(
            either(
                ref("TrunkedChannel"),
                ref("TrunkedRadio"),
                ref("TrunkedPair"),
                ref("TrunkedAffiliation"),
            )
        ),
        total=I,
    ),
)

_MEASURES = {
    "freq_hz": I,
    "bandwidth_hz": N,
    "seconds": N,
    "snr_db": N,
    "symbol_rate": N,
    "deviation_hz": N,
    "repeat_seconds": N,
}
_MEASURED = {
    "recording": REC,
    "t": T,
    "modulation": nullable(S),
    **{name: nullable(schema) for name, schema in _MEASURES.items()},
}
_SHAPE = {"occupied_hz": nullable(N), "line_hz": nullable(N)}
_DIFFERENCE = obj(optional={**_MEASURES, "occupied_hz": N, "line_hz": N, "modulation": B})
_FAINT_DETAIL = obj(
    optional={
        "periodicity": obj(optional={"transition_hz": N, "power_hz": N, "interval_ms": N}),
        "fragment": obj(
            optional={
                "symbols": N,
                "symbol_rate": N,
                "offset_hz": N,
                "slot_type": N,
                "levels": N,
                "protocol": enum("dmr", "flex"),
                "certainty": enum("likely"),
            }
        ),
    }
)
_MEMBER = ref("UnknownMember")
_FULL = KEY | {"minLength": 64}
_OVERLAP = obj(
    key=nullable(KEY),
    recording=nullable(REC),
    protocol=nullable(S),
    title=S,
    reason=enum("overlap", "measured", "packet", "sideband", "steady", "receiver", "together")
    | {
        "description": "overlap: same time and frequency as a checked signal. measured: a direct "
        "measurement in a clip. packet: starts and stops with a checked packet beside it. "
        "sideband: inside a measured pulse train. steady: a carrier without data that never stops "
        "and fits a common clock. receiver: the same, at a fixed place in the receiver's own "
        "sample rate. together: a carrier without data that stops and starts at the same moments "
        "as at least three others. The last three name no item, so recording, key, protocol and "
        "offset_hz are null."
    },
    offset_hz=nullable(I)
    | {"description": "How far the unknown signal lies above the item that explains it."},
    clock=nullable(S)
    | {"description": "The clock that a steady line fits. It may still have another source."},
)
_BURST = _MEASURED | {"uid": REC}
_ENERGY = _SHAPE | {"noise": obj(above_window_db=N), "levels": nullable(I), "detail": _FAINT_DETAIL}
_REVIEW = {"explained": B, "membership": S}
_OMIT = arr(either(obj(key=_FULL, recording=REC), _MEMBER)) | {"maxItems": 10_000}
_UNKNOWN = obj(
    **_STATE,
    after=nullable(S),
    through=nullable(T),
    writable=B,
    explained=arr(obj(protocol=nullable(S), title=S, count=I, category=S)),
    hidden=nullable(I)
    | {
        "description": "Matching rows that this page of faint energy left out as likely noise. "
        "Null in other views and with noise=1."
    },
    optional={
        "members": I,
        "membership": S,
        "waveforms": arr(obj(recording=REC, key=_FULL)),
        "waveform_error": S,
        "receivers": arr(S) | {"description": "Receiver labels on this page, for suggestions."},
        "spectra": arr(REC)
        | {
            "description": "Recordings on this page with stored spectra, when clips are configured."
        },
    },
    names={"type": "object", "additionalProperties": S},
    reference=nullable(obj(**_MEASURED, key=_FULL, optional=_SHAPE | {"overlap": _OVERLAP})),
    items=arr(
        either(
            _MEMBER,
            obj(
                **_MEASURED,
                key=_FULL,
                group=UUID,
                members=I,
                best_snr_db=nullable(N),
                snr_quartiles=nullable(arr(N) | {"minItems": 2, "maxItems": 2})
                | {
                    "description": "Lower and upper strength quartiles in dB, null if none measured."
                },
                repeat_counts=arr(I | {"minimum": 0})
                | {
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Measured repeat intervals in seconds: below 1, 1 to below 10, "
                    "10 to below 60, and 60 or more.",
                },
                structured=B,
                repeating=B,
                optional=_SHAPE | {"overlap": _OVERLAP},
            ),
            obj(**_BURST, optional=_ENERGY),
            obj(key=_FULL, recording=REC, t=T, group=UUID, joined=B),
        )
    ),
)

_TEXT = S | {"maxLength": 256}
_HEARD = {"key": KEY, "recording": REC, "t": T, "checked": _CHECK}
_RECEPTION = ref("DeviceReception")
_DEVICE = obj(
    device=_IDENTITY,
    receptions=I,
    readings=I,
    freq_hz=I,
    interval_s=nullable(N),
    names=arr(S),
    units=arr(S),
    battery_low=B
    | {"description": "The latest clear, checked report explicitly says the battery is low."},
    also_heard=nullable(_RECEPTION),
    last_heard=_RECEPTION,
    last_measured=nullable(_RECEPTION),
    optional={
        "stale": B,
        "metrics": arr(
            obj(
                name=S,
                unit=nullable(S),
                t=T,
                value=N,
                points=arr(obj(t=T, value=N, break_before=B)),
            )
        ),
    },
)
_SERIES = obj(
    name=S,
    unit=nullable(S),
    readings=I,
    points=arr(obj(**_HEARD, value=N, break_before=B)),
    optional={"buckets": arr(obj(t=T, until=T, min=N, max=N, samples=I))},
)
_PACKETS = {
    **_SPAN,
    "after": AFTER,
    "type": _TEXT,
    "check": _CHECK,
    "symbol_rate": N | {"exclusiveMinimum": 0},
    "tolerance": N | {"minimum": 0, "default": 0, "description": "Symbol rate tolerance in baud."},
    "variant": _TEXT,
    "address": _TEXT,
    "path": _TEXT | {"description": "Match any one hop."},
    "freq": I
    | {
        "minimum": 0,
        "maximum": 9_999_999_999_999,
        "description": "Exact observed frequency in Hz.",
    },
    "receiver": _TEXT | {"description": "Exact recording receiver label."},
    "encrypted": enum("true", "false"),
    "protection": enum(*content.TIERS),
    "payload_checked": enum("true", "false", "absent", "unknown")
    | {
        "description": "LoRa CRC: passed, present but not verified, not present, or presence not known. Not the reception check."
    },
    "tag": _TEXT | {"description": "Exact viewer tag name, ignoring case."},
    "q": _TEXT | {"description": "Words to find in clear decoded fields, text or protocol."},
    "id": _TEXT | {"description": "A whole identity or its value."},
    "snr_min": N | {"description": "Minimum signal-to-noise ratio in dB."},
    "sort": enum("newest", "oldest", "frequency", "strongest")
    | {
        "default": "newest",
        "description": "Frequency is ascending; strongest sorts by SNR with unmeasured packets last.",
    },
}
_PACKET = obj(
    **_HEARD,
    type=S,
    title=S,
    encrypted=B,
    protection=enum(*content.TIERS),
    header_only=B,
    optional={"key_source": nullable(S)},
    symbol_rate=nullable(N),
    variant=nullable(S),
    address=nullable(S),
    path=arr(S),
    path_hidden=B,
    payload_check=nullable(obj(present=nullable(B), passed=nullable(B))),
    freq_hz=I,
    snr_db=nullable(N),
    receiver=nullable(S),
    primary_party=nullable(S),
    raw_hash=nullable(S | {"description": "SHA-256 of clear frame bytes, for grouping repeats."}),
    decoded_summary={
        "type": "object",
        "additionalProperties": either(S, N),
        "description": "Selected decoded fields only. Empty for protected and partial items. No payload bytes or text.",
    },
    summary=arr(obj(name=S, label=S, value=S))
    | {"description": "Protocol-aware summary pills for clear, verified rows."},
)

SCHEMAS = {
    "AnalysisCell": obj(
        **_SPAN,
        hz=nullable(I),
        receptions=I,
        transmissions=I,
        frames=I,
        covered_seconds=N,
        receptions_per_hour=nullable(N),
        transmissions_per_hour=nullable(N),
    ),
    "SummaryIdentity": obj(
        id=S, scheme=S, value=S, name=nullable(S), optional={"network": S, "stored": nullable(S)}
    ),
    "TrunkedPerson": obj(id=S, value=S, name=nullable(S), optional={"stored": nullable(S)}),
    "TrunkedAffiliation": obj(unit=_PERSON, talkgroup=_PERSON, last=T)
    | {
        "description": "Latest observed unit-to-group activity in this selection, not confirmed membership."
    },
    "TrunkedChannel": obj(
        **_RANK,
        freq_hz=I,
        system=_SYSTEM,
        frames=I,
        calls=I,
        optional={
            "clear_calls": I,
            "protocol": S,
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
        },
    ),
    "TrunkedRadio": obj(
        **_RANK,
        who=_PERSON,
        frames=I,
        calls=I,
        encrypted=I,
        optional={
            "clear_calls": I
            | {"description": "Calls not marked encrypted, not a count of stored audio."},
            "freq_hz": I
            | {
                "description": "Observed primary talkgroup frequency. Prefers the most calls, then the most items, then the lowest frequency."
            },
            "system": _SYSTEM
            | {"description": "System observed on the primary talkgroup frequency."},
            "protocol": S,
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
        },
    ),
    "TrunkedPair": obj(**_RANK, **{"from": _PERSON, "to": _PERSON}, kind=S),
    "UnknownMember": obj(
        **_MEASURED,
        key=_FULL,
        group=UUID,
        optional=_SHAPE | {"difference": _DIFFERENCE, "overlap": _OVERLAP},
    ),
    "DeviceReception": obj(
        **_HEARD,
        reading_state=enum("encrypted", "measured", "not_decoded", "missing"),
        protection=enum(*content.TIERS),
        header_only=B,
        name=nullable(S),
        unit=nullable(S),
        value=nullable(N),
        optional={"key_source": nullable(S)},
    ),
}

_CELL = ref("AnalysisCell")
_DAY_DATE = S | {"format": "date"}
_DAY_CALL = obj(key=KEY, rec=REC, t=T, hz=I, calls=I, speakers=I, seconds=N, most=B, longest=B)
_DAY_FIRST = obj(
    total=I,
    items=arr(
        obj(
            t=T,
            hz=nullable(I),
            optional={"scheme": S, "value": S, "id": S, "group": UUID, "key": KEY, "rec": REC},
        )
    ),
)
_DAY_PAGE = obj(
    recordings=I,
    incomplete=I,
    seconds=N,
    counts=obj(call=I, message=I, signal=I, frame=I, positions=I),
    channels=arr(
        obj(
            hz=I,
            items=I,
            past=I,
            seconds=N,
            past_days=I,
            past_seconds=N,
            rate=nullable(N),
            normal=nullable(N),
            total=I,
        )
    ),
    first=obj(talkgroup=_DAY_FIRST, device=_DAY_FIRST, protocol=_DAY_FIRST, unknown=_DAY_FIRST),
    conversations=arr(_DAY_CALL),
    pictures=arr(obj(key=KEY, rec=REC, source=S, total=I)),
    devices=arr(obj(scheme=S, value=S, reports=I, total=I, id=S)),
    bands=arr(obj(low=I, high=I, seconds=N, heard=I, total=I)),
    absent=arr(obj(low=I, high=I, seconds=N, total=I)),
    optional={"matches": arr(_DAY_CALL)},
)

OPERATIONS = {
    "GET /day": op(
        obj(
            **_STATE,
            **_SPAN,
            date=_DAY_DATE,
            calendar=arr(_DAY_DATE),
            state=enum("ready", "pending", "absent"),
            page=nullable(_DAY_PAGE),
            built=nullable(T),
            history=I,
        ),
        query={
            "date": _DAY_DATE,
            "words": S | {"maxLength": 80},
            "zone": S | {"default": "Europe/London"},
        },
        description="Civil day in the chosen IANA zone, latest by default. Words select calls with all the words in their transcript. Rates count receptions per recorded hour.",
    ),
    "GET /unusual": op(
        either(
            obj(**_STATE, complete={"const": False}, message=S),
            obj(
                **_STATE,
                complete={"const": True},
                periods=arr(obj(**_SPAN, seconds=N)) | _FIVE,
                kinds=arr(enum("call", "message", "signal")),
                omitted=I,
                totals=obj(
                    channels=I,
                    busier=I,
                    new=I,
                    optional={"quieter_channels": I, "quieter_identities": I},
                ),
                channels=arr(obj(**_CHANGE, hz=I)),
                busier=_CHANGED_ID,
                new=_CHANGED_ID,
                optional={
                    "quieter_channels": arr(obj(**_CHANGE, hz=I)),
                    "quieter_identities": _CHANGED_ID,
                },
            ),
        ),
        query={
            "date": required(S | {"format": "date"}),
            "zone": S | {"default": "Europe/London"},
            "start": _LOCAL_TIME | {"default": "18:00"},
            "end": _LOCAL_TIME | {"default": "00:00"},
        },
        description="Compare local times with the four previous weeks. An earlier end falls on the following day. "
        "Samples follow periods, newest first. Increase is signed and counts transmissions per covered hour.",
    ),
    "GET /analysis/choices": op(
        obj(
            receivers=arr(S),
            latest=nullable(T),
            optional={"periods": arr(obj(**_SPAN)) | {"maxItems": 2}},
        ),
        query=SEARCH,
        description="Suggested recording spans, newest first. Receiver, frequency and recording filters narrow the choices.",
    ),
    "GET /analysis": op(
        either(
            obj(complete={"const": False}, message=S),
            obj(
                complete={"const": True},
                **_STATE,
                filter=ref("Filter"),
                read=arr(ref("SearchTerm")),
                total=_CELL,
                hours=arr(_CELL),
                days=arr(_CELL),
                channels=arr(_CELL),
                gaps=arr(obj(**_SPAN, hz=I, seconds=N)),
                optional={"comparison_channels": arr(_CELL)},
            ),
        ),
        query=SEARCH | {"channel": arr(_HZ) | {"maxItems": 10}},
        description="Supply from and to in q or filter, up to eight days apart. "
        "The default counts calls and messages. Use an explicit signal scope to include unknown signals. "
        "Repeat channel for additional exact frequencies, including quiet channels. "
        "Narrow the search if complete is false. A period can hold up to 25000 matches.",
    ),
    "GET /summary/counts": op(_COUNTS, query=_HOURS),
    "GET /summary/channels": op(
        obj(
            **_STATE,
            channels=arr(_CHANNEL),
            more=B,
            optional={"activity_mhz": arr(obj(freq_mhz=I, type=S, seconds=N))},
        ),
        query={
            "low": _HZ,
            "high": _HZ,
            "limit": _LIMIT,
            "offset": _OFFSET,
            "order": enum("frequency", "events", "airtime", "first", "last"),
            "directory": enum("no", "yes"),
            "raster": enum("0", "6250", "12500"),
        },
        description="Include low and exclude high, before rounding to a raster. Each row lists "
        "its observed exact frequency and protocol tunings, busiest first. Directory mode adds "
        "recorded examples, exact-frequency airtime where available and separate whole-MHz totals. "
        "If more is true, the limit cut the list short.",
    ),
    "GET /summary/identities": op(
        obj(**_STATE, identities=arr(_IDENTITY_USE), more=B, writable=B),
        query={
            **_PEOPLE,
            "scheme": S,
            "role": S,
            "named": enum("yes", "no"),
            "q": S,
            "order": enum("events", "first", "last"),
        },
    ),
    "GET /summary/pairs": op(
        obj(**_STATE, pairs=arr(_PAIR), more=B),
        query={**_PEOPLE, "order": enum("events", "calls", "first", "last")},
    ),
    "GET /identities/entities": op(
        obj(entities=arr(obj(name=S, members=arr(_ENTITY_MEMBER))), writable=B)
    ),
    "GET /trunked/sites": op(
        obj(**_PAGE, sites=arr(_TRUNKED_SITE)),
        query={**_TRUNKED, "after": AFTER, "marker": MARKER},
        description="Summarises up to 200 checked DMR and TETRA broadcasts in a section. "
        "Continue with after, even when no site could be identified. These are observations, "
        "not current network state. Channel and slot numbers are not frequencies.",
    ),
    "GET /trunked/items": op(
        obj(**_PAGE, items=arr(_TRUNKED_ITEM), arrivals=_ARRIVALS),
        query={
            **_TRUNKED,
            "view": _VIEW,
            "after": AFTER,
            "marker": MARKER,
            "limit": I | {"minimum": 1, "maximum": 100, "default": 40},
        },
        description="Give each filter once. Continue with after even when the page is empty.",
    ),
    "GET /trunked/summary": op(
        _TRUNKED_SUMMARY,
        query={
            **_TRUNKED,
            "after": AFTER,
            "marker": MARKER,
            "view": enum(
                "overview",
                "channels",
                "groups",
                "pairs",
                "handsets",
                "frames",
                "timeline",
                "affiliations",
            )
            | {"default": "overview"},
            "all": S
            | {
                "description": "Use yes for all ranks instead of 40. Overview always returns up to 7."
            },
            "sort": S
            | {
                "description": "Rank before limiting rows. Prefix a field with - for descending order. "
                "Overview: events, calls, last. Channels and groups: events, calls, clear_calls, first, last, freq, frames, system. "
                "Handsets: events, calls, clear_calls, first, last, unit. Pairs: events, first, last, sender, recipient, kind. "
                "Affiliations: last, unit, group. Omit to keep the default (last descending for affiliations, events descending otherwise). "
                "Sorted group ranks also include their observed primary frequency and system. Use kind=call for voice-only pairs."
            },
        },
        description="Hourly summaries omit pending recordings. Otherwise pass after to continue "
        "through sections of up to 10000 items. Sorting changes ranks within each section, not the time cursor.",
    ),
    "GET /trunked/arrivals": op(
        _ARRIVALS,
        query={**_TRUNKED, "view": _VIEW, "marker": required(MARKER)},
    ),
    "GET /unknown": op(
        _UNKNOWN,
        query={
            "view": enum("clear", "faint", "moves", "groups") | {"default": "clear"},
            "group": UUID | {"description": "Only for clear readings and membership changes."},
            "explained": enum("1")
            | {"description": "Include readings that a known signal or a clock explains."},
            "noise": enum("1") | {"description": "Include likely noise in faint energy, marked."},
            "category": S
            | {
                "description": "Only this explained category from the response. Groups and clear list only."
            },
            "from": T | {"description": "First included time. Groups and clear or faint lists."},
            "to": T | {"description": "First excluded time. Groups and clear or faint lists."},
            "receiver": S
            | {"description": "Exact receiver label. Groups and clear or faint lists."},
            "repeating": enum("1")
            | {
                "description": "Repeating groups or clear readings with a measured repeat interval."
            },
            "sort": enum("members", "peak", "newest", "frequency", "bandwidth")
            | {
                "description": "Sort all matching groups; frequency and bandwidth use the lowest matching measurement. "
                "For clear and faint lists, peak, frequency and bandwidth only reorder each chronological page. "
                "The defaults are ranked groups and newest readings."
            },
            "after": AFTER,
            "modulation": S | {"description": "Exact match ignoring case."},
            "levels": S | {"description": "Faint only. Number or inclusive range such as 2..4."},
            "has_periodicity": enum("1", "0")
            | {"description": "Faint only. 1 requires a measurement, 0 requires none."},
            **{
                name: S | {"description": "Number or inclusive range such as 10..30."}
                for name in _MEASURES
            },
            **{
                name: S
                | {
                    "description": "Frequency in Hz. Number, inclusive range or a single bound such as 10.. or ..30."
                }
                for name in _SHAPE
            },
        },
        description="Groups rank all matching members. Clear and faint apply measurement filters "
        "before paging. Receiver and category filters, the repeating filter on clear readings, and "
        "likely noise checks can yield a short or empty page: follow after until null. "
        "The moves view ignores measurements.",
    ),
    "GET /unknown/faint/{uid}": op(
        obj(
            **_BURST,
            receiver=nullable(S),
            range=obj(optional={"first": I, "samples": I, "low": I, "high": I}),
            optional=_ENERGY,
        ),
        query={"recording": required(REC), "at": required(T)},
        description="Measurements for one faint burst, without an editable item key. "
        "The Workbench sample range is empty when not known.",
    ),
    "GET /unknown/survey": op(
        obj(
            survey=nullable(obj(snapshot=UUID, imported=T, ungrouped=nullable(I), total=I)),
            groups=arr(
                obj(
                    number=I,
                    size=I,
                    signature=obj(
                        occupied_hz=N,
                        burst_s=N,
                        repeat_s=nullable(N),
                        envelope_cv=N,
                        carrier_fraction=N,
                        deviation_hz=N,
                        levels=I,
                        line_hz=nullable(N),
                        line_db=N,
                        waveform=arr(S),
                    ),
                    frequencies=arr(I),
                    optional={"signals": arr(obj(key=UUID, hz=I, heard=I))},
                )
            ),
            after=nullable(I),
        ),
        query={"snapshot": UUID, "number": I, "after": I},
        description="Latest survey unless snapshot is supplied. Keep that snapshot for paging "
        "or give a group number with it to list member signals alongside sample frequencies.",
    ),
    "GET /unknown/similar": op(
        obj(items=arr(obj(recording=REC, key=_FULL, t=T, freq_hz=I))),
        query={"recording": required(REC), "key": required(_FULL)},
        description="Up to five unverified shape matches in the active local model space.",
    ),
    "POST /unknown/preview": op(
        obj(selection=UUID, items=I, target=nullable(UUID)),
        body=either(
            obj(group=UUID, action=enum("merge"), target=UUID, optional={**_REVIEW, "omit": _OMIT}),
            obj(
                group=UUID,
                action=enum("split"),
                omit=_OMIT | {"minItems": 1},
                optional={**_REVIEW, "target": nullable(UUID)},
            ),
            obj(
                group=UUID,
                action=enum("tag"),
                optional={**_REVIEW, "omit": _OMIT, "target": nullable(UUID)},
            ),
        ),
        responses={"409": response(ref("Error"), description="Review the current members again.")},
        description="Use full item keys in omit. A merge needs a different group with members.",
    ),
    "GET /devices": op(
        either(
            obj(
                devices=arr(_DEVICE),
                after=nullable(AFTER),
                next=nullable(S),
                series=arr(_SERIES),
                more_series=B,
                recent=arr(_RECEPTION),
                optional={"choices": obj(names=arr(S), units=arr(S))},
            ),
            obj(
                channels=arr(
                    obj(
                        protocol=S,
                        title=S,
                        freq_hz=I,
                        latest=T,
                        metrics=arr(
                            obj(
                                name=S,
                                unit=nullable(S),
                                readings=I,
                                min=N,
                                max=N,
                            )
                        ),
                    )
                ),
                after=nullable(AFTER),
                next=nullable(S),
                series=arr(_SERIES),
                more_series=B,
            ),
        ),
        query={
            **_SPAN,
            "tab": enum("sensors", "meters", "telemetry") | {"default": "sensors"},
            "device": _WHO,
            "protocol": _TEXT
            | {
                "description": "Exact stored protocol. For one telemetry channel, also supply freq_hz."
            },
            "freq_hz": I | {"minimum": 0, "maximum": 2**63 - 1},
            "name": _TEXT,
            "unit": _TEXT,
            "q": _TEXT
            | {"description": "Part of a device ID or saved display name, ignoring case."},
            "scheme": _TEXT | {"description": "Exact identity scheme."},
            "freq": I
            | {
                "minimum": 0,
                "maximum": 2**63 - 1,
                "description": "Exact frequency of the last reception in Hz.",
            },
            "checked": _CHECK | {"description": "Check on the last reception."},
            "stale": enum("true", "false"),
            "low_battery": enum("true", "false"),
            "sort": enum("last_heard", "receptions", "readings", "frequency", "interval", "stale"),
            "profile": enum("1")
            | {
                "description": "On the named-device list, include archive choices and up to four current readings with recent points per card."
            },
            "after": AFTER,
        },
        description="Next is an alias for after. A device adds up to 12 series and 25 recent receptions. "
        "The telemetry tab groups unattributed readings by protocol and frequency. Selecting a channel "
        "adds up to 12 series. Series above 240 readings use buckets instead of points. Name and unit "
        "filter readings without lowering a device's reception count. Keep the same named-device filters and sort when paging. "
        "Frequency and mean interval sort low first; other sorts put the highest first, with the latest reception breaking ties.",
    ),
    "GET /packets": op(
        obj(
            items=arr(_PACKET),
            after=nullable(AFTER),
            next=nullable(S),
            types=arr(obj(type=S, title=S)),
        ),
        query=_PACKETS,
        description="Keep the same filters and sort when continuing with after (also called next), even if none of the candidates matched.",
    ),
    "GET /packets/count": op(
        obj(count=I, complete=B),
        query=_PACKETS,
        description="With a symbol rate, variant, address, path, receiver or LoRa CRC filter, count matches in up to 1000 "
        "candidates after the cursor. Otherwise ignore after and count up to 10000 (or use an exact precomputed count).",
    ),
}
