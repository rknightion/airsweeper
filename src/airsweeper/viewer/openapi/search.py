"""Search pages, conversation playback, message previews and position reports."""

from airsweeper.viewer import content
from airsweeper.viewer.export import MOST_NAMED, POSITION_MEDIA
from airsweeper.viewer.openapi.items import SEGMENT_TIMES, TRANSCRIPT_METADATA, TRANSCRIPT_SEGMENTS
from airsweeper.viewer.openapi.schema import (
    AFTER,
    BINARY,
    KEY,
    LIMIT,
    MARKER,
    REC,
    SEARCH,
    UUID,
    B,
    I,
    N,
    S,
    Schema,
    T,
    arr,
    either,
    enum,
    nullable,
    obj,
    op,
    ref,
    required,
)
from airsweeper.viewer.speech_status import STATES

_OFFSETS = arr(I) | {
    "minItems": 2,
    "maxItems": 2,
    "description": "Start and exclusive end in Unicode code points, counting from zero.",
}
_AGE = {"loading": B, "refreshed": nullable(T)}
_PAGE = {
    **_AGE,
    "after": nullable(AFTER),
    "marker": MARKER,
    "complete": B,
    "searched_back_to": nullable(T),
    "empty": nullable(enum("indexing", "no_capture", "no_matches")),
    "captured": B,
    "last_recorded": nullable(T),
    "notes": arr(S),
    "indexing": B,
}
_RESULT = {
    **_PAGE,
    "read": arr(ref("SearchTerm")),
    "filter": ref("Filter"),
    "titles": {"type": "object", "additionalProperties": S},
}
_PERSON = {"id": S, "value": S, "name": nullable(S)}
_IDENTITY = {**_PERSON, "scheme": S}
_CALLER = obj(**_PERSON, optional={"scheme": S, "network": S, "stored": nullable(S)})
_CARD_ORDER = enum("newest", "oldest", "longest", "shortest", "most_calls")
_SEARCH_ORDERS = (
    "newest",
    "oldest",
    "strongest",
    "weakest",
    "frequency",
    "frequency_desc",
    "longest",
    "shortest",
    "relevance",
)
_DURING = S | {"minLength": 1, "maxLength": 500, "description": "Literal text during calls."}
_MESSAGE = obj(t=T, mode=nullable(S), text=S)
_CHOICES = arr(obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)}, calls=I))
_ITEM = {
    "key": KEY,
    "recording": REC,
    "t": T,
    "kind": enum("frame", "message", "call", "signal"),
    "type": S,
    "title": S,
    "freq_hz": I,
    "seconds": nullable(N),
    "snr_db": nullable(N),
    "checked": enum("passed", "failed", "none"),
    "encrypted": B,
    "protection": enum(*content.TIERS),
    "header_only": B,
    "frame_type": nullable(S),
    "receiver": nullable(S),
    "text": nullable(S | {"maxLength": 300}),
    "tags": arr(S),
    "identities": arr(obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)}, role=S)),
    "matched": arr(ref("SearchMatch")),
}
_ITEM_OPTIONAL = {
    "primary_party": nullable(S),
    "raw_hash": nullable(
        S | {"description": "SHA-256 of clear frame bytes, for grouping repeats."}
    ),
}
_PLACE = {
    "several": {"const": False},
    "key": KEY,
    "recording": REC,
    "from": nullable(T),
    "to": nullable(T),
}
_TRANSCRIPT_STATE = enum(
    "done", "waiting", "no_speech", "failed", "none", "not_possible", "too_short"
)
_READING = TRANSCRIPT_METADATA | {"version": S, "failure": S}

_SPEECH_STATE = enum(*STATES)
_SPEECH_READING = obj(
    model=S,
    state=_SPEECH_STATE,
    optional={"version": S, "score": N},
) | {
    "description": "Queue state of the exact representative. A visible score is in this model and version's own scale, not a probability."
}
_SPEECH_VIEW = enum("cards", "rows") | {"default": "cards"}

SCHEMAS = {
    "SpeechSelector": obj(
        model=S | {"pattern": "^[A-Za-z0-9_-]{1,100}$"},
        optional={
            "state": _SPEECH_STATE,
            "version": S | {"maxLength": 200},
            "score_below": N | {"minimum": -1e39, "maximum": 1e39},
            "generation": S | {"pattern": "^[a-f0-9]{32}$"},
        },
    )
    | {
        "description": "One registered speech model. Omit state for all its states. "
        "score_below is exclusive and requires an exact version and done (or no state). Missing scores never match. "
        "For an unfiltered row drill-down by state, pass the generation from speech coverage to expire on a change."
    },
    # A role is a separate term from the identity it qualifies.
    "SearchTerm": obj(text=S, at=_OFFSETS, says=S, filter=either(ref("Filter"), obj(roles=arr(S)))),
    "SearchMatch": obj(asked=S, **{"in": arr(S)}, optional={"identities": arr(obj(id=S, role=S))}),
    "NamePossibility": obj(
        id=UUID,
        subject=S,
        label=nullable(S),
        confidence=enum("name", "context"),
    )
    | {"description": "Top open name suggestion for a channel or active talkgroup."},
    "SearchItem": obj(
        **_ITEM,
        sound=B,
        optional={
            **_ITEM_OPTIONAL,
            "key_source": nullable(S),
            "unconfirmed": B,
            "call_metadata": ref("CallMetadata"),
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
            "transcript": enum("done", "no_speech", "waiting", "failed", "not_allowed")
            | {"description": "Calls only. Only done matches has:transcript."},
        },
    ),
    "MessagePreview": obj(
        **_ITEM,
        sound=nullable(B),  # Redacted on encrypted messages.
        optional={
            **_ITEM_OPTIONAL,
            "key_source": nullable(S),
            "unconfirmed": B,
            "report": S,
            "summary": arr(obj(name=S, label=S, value=S)),
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
            "text_state": enum("available", "hidden", "absent"),
            "payload_state": nullable(enum("complete", "incomplete", "encrypted")),
        },
    ),
    "ThreadItem": obj(
        key=KEY,
        recording=REC,
        t=T,
        kind=enum("message", "frame"),
        type=S,
        title=S,
        encrypted=B,
        checked=enum("passed", "failed", "none"),
        text=nullable(S),
        text_state=enum("available", "hidden", "absent"),
        payload_state=nullable(enum("complete", "incomplete", "encrypted")),
        identities=arr(obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)}, role=S)),
        meta={"type": "object"},
        current=B,
    ),
    "MessageThread": either(
        obj(
            several={"const": True},
            items=arr(obj(key=KEY, recording=REC, t=T, receiver=nullable(S))),
        ),
        obj(
            several={"const": False},
            thread=nullable(
                obj(
                    type=S,
                    title=S,
                    by=enum("recipient", "party", "channel"),
                    window_seconds=I,
                    limit=I,
                )
            ),
            optional={"current": obj(key=KEY, recording=REC)},
            items=arr(ref("ThreadItem")),
        ),
    ),
    "SearchPage": obj(
        **_RESULT,
        items=arr(ref("SearchItem")),
        also_identities=arr(S),
        sort=enum(*_SEARCH_ORDERS),
        optional={"writable": B},
    ),
    "SearchCount": obj(
        count=I, state=enum("exact", "at least", "working", "stale"), after=nullable(AFTER)
    )
    | {"description": "A working count is cumulative. Resume with its own after token."},
    "SearchArrivals": obj(count=I, state=enum("exact", "at least")),
    "Freeze": obj(
        optional={
            **SEARCH,
            "filter": either(ref("Filter"), S | {"description": "Filter encoded as JSON."}),
            "marker": nullable(MARKER),
        },
    ),
    "Frozen": obj(selection=UUID, items=I, filter=ref("Filter")),
    "ConversationCard": obj(
        key=KEY,
        recording=REC,
        start=T,
        seconds=N | {"description": "The whole conversation span, including gaps."},
        calls=I,
        matching=I,
        optional={
            "key_source": nullable(S),
            "call_metadata": ref("CallMetadata")
            | {"description": "Metadata of the call the card opens."},
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
            "slot": nullable(I),
            "colour": nullable(I),
            "ran": I,
            "nac": I,
            "network": S,
            "matching_seconds": N
            | {
                "minimum": 0,
                "description": "Audio total used to rank this card. Only present for longest and "
                "shortest. Counts one reception per matching call. Uses the call duration if the "
                "audio length is missing, zero if both are missing, and floors negative lengths at zero.",
            },
            "transcript": obj(
                state=_TRANSCRIPT_STATE,
                model=nullable(S),
                optional=_READING | {"segments": arr(obj(**SEGMENT_TIMES))},
            )
            | {"description": "Reading of the call the card opens, not of the preview text."},
        },
        transcribed=I | {"description": "Calls with words, counting duplicate receptions once."},
        matched=arr(ref("SearchMatch")),
        tags=arr(S),
        speakers=arr(_CALLER),
        more_speakers=I,
        to=nullable(_CALLER),
        freq_hz=I,
        type=S,
        title=S,
        encrypted=B,
        protection=enum(*content.TIERS),
        header_only=B,
        some_encrypted=B,
        sound=B,
        first_words=nullable(S),
        found=nullable(obj(text=S, at=nullable(_OFFSETS))),
        members=arr(obj(key=KEY, recording=REC, sound=B)),
    )
    | {"description": "Opens at the first matching call. Members exclude duplicate receptions."},
    "ConversationCall": obj(
        optional={
            "key_source": nullable(S),
            "boundary": either(enum("start"), obj(key=KEY, recording=REC)),
            "voice_matching_off": B,
            "channel_name": nullable(S),
            "suggestion": ref("NamePossibility"),
            "ran": I,
            "nac": I,
            "network": S,
            "turns": arr(
                obj(
                    label=S,
                    first_sample=nullable(I),
                    stop_sample=nullable(I),
                    profile=nullable(UUID),
                    name=nullable(S),
                )
            ),
        },
        key=KEY,
        recording=REC,
        copy_of=nullable(KEY),
        t=T,
        seconds=nullable(N),
        freq_hz=I,
        type=nullable(S),
        title=S,
        status=S,
        slot=nullable(I),
        colour=nullable(I),
        receiver=nullable(S),
        encrypted=B,
        protection=enum(*content.TIERS),
        header_only=B,
        speaker=nullable(
            either(
                obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)}),
                obj(id={"type": "null"}, value=S, name=nullable(S)),
            )
        ),
        to=nullable(obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)})),
        joined=nullable(obj(gap=nullable(N), uncertain=B)),
        audio=enum("encrypted", "left_out", "not_stored", "stored"),
        transcript=obj(
            state=_TRANSCRIPT_STATE,
            text=nullable(S),
            model=nullable(S),
            optional=_READING
            | {
                "segments": TRANSCRIPT_SEGMENTS,
                "alternative": obj(text=S, agreeing=I, tunings=I),
            },
        ),
    ),
    "ConversationDetail": either(
        obj(several={"const": True}, items=arr(ref("ItemRef"))),
        obj(
            **_PLACE,
            kind=enum("message", "frame", "signal"),
            calls=arr(ref("ConversationCall")) | {"maxItems": 0},
        ),
        obj(
            **_PLACE,
            kind=enum("call"),
            grouping=nullable(obj(reason=S, uncertain=B, version=I, limit_seconds=nullable(N))),
            start=nullable(T),
            end=nullable(T),
            total=I,
            copies=I,
            earlier=I,
            later=I,
            calls=arr(ref("ConversationCall")),
            optional={
                "messages": arr(_MESSAGE) | {"maxItems": 100},
                "more_messages": B,
                "message_match": _MESSAGE,
                "channel_name": nullable(S),
                "suggestion": ref("NamePossibility"),
            },
        ),
    ),
    "PositionPoint": obj(
        key=KEY,
        recording=REC,
        t=T,
        latitude=N,
        longitude=N,
        altitude_m=nullable(N),
        speed_kmh=nullable(N),
        course_deg=nullable(N),
        receiver=S,
        snr_db=nullable(N),
        accuracy_m=nullable(N),
        cell_minutes=nullable(N),
        report=enum("Handset location", "Text with position", "Position report"),
        station=nullable(obj(**_IDENTITY, optional={"network": S, "stored": nullable(S)})),
        previous=nullable(ref("ItemRef")),
        gap=B,
        optional={
            "vertical_speed_ms": N,
            "altitude_accuracy_m": N | {"minimum": 0},
            "mnis_application": I | {"minimum": 0, "maximum": 255},
            "action": S,
            "freq_hz": I,
            "type": nullable(S),
            "format": S,
        },
    ),
}


def _speech_item(item: Schema) -> Schema:
    # Extend a complete record. With allOf, a strict reader would check each
    # half separately and reject the fields from the other half.
    return item | {
        "properties": item["properties"] | {"speech": _SPEECH_READING},
        "required": [*item["required"], "speech"],
    }


SCHEMAS["SpeechWorklist"] = either(
    *(
        obj(
            **_RESULT,
            sort={"const": "newest"},
            view={"const": view},
            total=I,
            items=arr(_speech_item(SCHEMAS[item])),
        )
        for view, item in (("cards", "ConversationCard"), ("rows", "SearchItem"))
    )
)

_LIST = SEARCH | {"limit": LIMIT, "after": AFTER}
_COUNT = SEARCH | {"marker": MARKER, "after": AFTER}
_ARRIVALS = SEARCH | {"marker": required(MARKER)}
_CHOICE = S | {"maxLength": 500, "description": "Exact number or part of a name."}
_SPEECH = {
    "speech": S
    | {
        "description": "SpeechSelector encoded as JSON. Use the bounded live queue, not indexed words."
    },
    "view": _SPEECH_VIEW,
}

OPERATIONS = {
    "GET /search": op(
        ref("SearchPage"),
        query=_LIST | {"sort": enum(*_SEARCH_ORDERS, "-t")},
        description="Continue until after is null, even on a short or empty page. "
        "Keep the filter and sort unchanged. Start again on 409 (other search) or 410 (expired list).",
    ),
    "GET /search/count": op(
        ref("SearchCount"),
        query=_COUNT | {"routine": S | {"description": "Presence counts excluded routine frames."}},
    ),
    "GET /search/identities": op(
        obj(
            **_AGE,
            state=enum("exact", "stale"),
            more=B,
            identities=arr(
                obj(
                    **_IDENTITY,
                    optional={"network": S, "stored": nullable(S)},
                    uses=arr(obj(role=S, kind=S, events=I)),
                )
            ),
        ),
        query=SEARCH,
        description="Up to 20 identities. The totals use only the time limits of the filter.",
    ),
    "GET /search/arrivals": op(ref("SearchArrivals"), query=_ARRIVALS),
    "GET /search/fields": op(
        obj(
            names=arr(S),
            types={"type": "object", "additionalProperties": arr(S)},
            exact=arr(S),
            optional={"enums": {"type": "object", "additionalProperties": arr(S)}},
        )
    ),
    "GET /search/choices": op(
        obj(
            types=arr(obj(type=S, title=S, optional={"events": I})),
            receivers=arr(obj(receiver=S, optional={"events": I})),
            optional={
                "kinds": arr(obj(kind=S, events=I)),
                "checks": arr(obj(checked=S, events=I)),
            },
        ),
        description="Type and receiver choices for Search. Unfiltered counts are included only "
        "when the search copy has per-recording totals.",
    ),
    "POST /search/freeze": op(ref("Frozen"), body=ref("Freeze")),
    "GET /calls/conversations": op(
        either(
            obj(
                **_RESULT,
                items=arr(ref("ConversationCard")),
                sort=_CARD_ORDER,
                optional={"writable": B},
            ),
            ref("SpeechWorklist"),
            obj(
                during=_DURING,
                items=arr(
                    obj(key=KEY, recording=REC, t=T, kind=enum("message", "transcript"), text=S)
                ),
                next=nullable(I),
            ),
        ),
        query=_LIST
        | _SPEECH
        | {
            "sort": _CARD_ORDER,
            "during": _DURING,
            "offset": I | {"minimum": 0, "maximum": 9999999},
        },
        description="Omit kinds or specify only call. Keep the order. Restart on regrouping (410). "
        "With during, get one transcript or checked message hit per conversation, newest first. "
        "Omit sort and after. Pass next as offset until null. Offset requires during. "
        "With speech, use newest order and structural call filters only, without during. Rows are exact "
        "queue representatives. Cards group those rows and their members contain only matching representatives. "
        "Both omit indexed previews. Coverage totals correspond to rows without other filters. "
        "409 speech_too_large or 503 speech_unavailable return no results or totals. "
        "Restart on 410 if the speech worklist changes.",
    ),
    "GET /calls/conversations/count": op(ref("SearchCount"), query=_COUNT | _SPEECH),
    "GET /calls/conversations/arrivals": op(
        ref("SearchArrivals"),
        query=_ARRIVALS | _SPEECH,
        description="With speech, check the page marker. Changes expire the page (410) rather than counting arrivals.",
    ),
    "POST /calls/conversations/freeze": op(
        ref("Frozen"),
        body=either(
            ref("Freeze"),
            obj(
                speech=ref("SpeechSelector"),
                optional=SCHEMAS["Freeze"]["properties"] | {"view": _SPEECH_VIEW},
            ),
        ),
        description="With speech, freeze matching queue representatives only, in either view. "
        "Pass the page marker to refuse a changed worklist (410).",
    ),
    "GET /calls/voices": op(
        either(
            obj(available={"const": False}),
            obj(
                available={"const": True},
                writable=B,
                enabled=B,
                exclude_hz=arr(I),
                exclude_protocols=arr(S),
                configured=B,
                blocked_hz=arr(I),
                blocked_protocols=arr(S),
            ),
        )
    ),
    "POST /calls/voices": op(
        obj(saved=B),
        body=either(
            obj(profile=UUID, name=S),
            obj(enabled=B),
            obj(enabled=B, freq_hz=I),
            obj(enabled=B, protocol=S),
            obj(purge=enum("all")),
            obj(purge=enum("profile"), profile=UUID),
            obj(purge=enum("channel"), freq_hz=I),
        ),
    ),
    "GET /calls/choices": op(
        obj(
            **_AGE,
            optional={
                "radios": _CHOICES,
                "talkgroups": _CHOICES,
                "types": arr(obj(type=S, title=S, calls=I)),
                "receivers": arr(obj(receiver=S, calls=I)),
                "tags": arr(obj(tag=S, calls=I)),
                "access": obj(
                    ran=arr(obj(value=S, calls=I)),
                    nac=arr(obj(value=S, calls=I)),
                    network=arr(obj(value=S, calls=I)),
                ),
            },
        ),
        query={"talkgroup": _CHOICE, "radio": _CHOICE},
        description="Ask without filters for types and up to 50 of each identity. "
        "A non-empty filter returns only the requested lists.",
    ),
    "GET /items/{key}/conversation": op(
        ref("ConversationDetail"),
        query=SEARCH
        | {
            "recording": REC,
            "side": enum("around", "before", "after") | {"default": "around"},
            "messages": enum("0", "1"),
            "during": _DURING,
        },
        description="Select a recording if several match. Around includes up to 100 calls each side. "
        "For more, ask before the first or after the last call. Search sets only from and to. "
        "Set messages=1 for up to 100 checked, clear messages. Only then may you repeat during "
        "to include a later matching excerpt for the selected call.",
    ),
    "GET /items/{key}/thread": op(
        ref("MessageThread"),
        query={
            "recording": REC,
            "limit": I | {"minimum": 1, "maximum": 200, "default": 100},
            "window": I
            | {
                "minimum": 1,
                "maximum": 604800,
                "default": 86400,
                "description": "Seconds each side of the item to include.",
            },
        },
        description="The bounded chronological text thread around a message or frame. "
        "Items share its protocol and recipient, channel, talkgroup or party pair. "
        "Withheld encrypted payloads stay redacted. Give recording if the key is in two recordings.",
    ),
    "GET /messages": op(
        obj(**_RESULT, items=arr(ref("MessagePreview"))),
        query=_LIST
        | {
            "sort": enum("newest", "oldest", "strongest", "frequency", "longest", "shortest", "-t")
            | {"default": "newest"},
        },
        description="The filter defaults to message_group messages. Batches and reports can omit preview states. "
        "Keep the filter and sort unchanged until after is null, even on a short or empty page. "
        "Use the returned filter and marker with /search/count.",
    ),
    **{
        f"POST /positions.{kind}": op(
            BINARY,
            media=media,
            body=obj(items=arr(ref("ItemRef")) | {"minItems": 1, "maxItems": MOST_NAMED}),
            headers={"Content-Disposition": {"schema": S}},
            description="Export checked reports only. Reload the map on 409 if a report changed.",
        )
        for kind, media in POSITION_MEDIA.items()
    },
    "GET /positions": op(
        obj(
            **_PAGE,
            points=arr(ref("PositionPoint")),
            gap_seconds=I,
            optional={"read": arr(ref("SearchTerm"))},
        ),
        query=_LIST,
        description="Includes only items with a position. Previous links stay within this page and "
        "station. A gap breaks the trail after gap_seconds. Read explains the typed Search terms.",
    ),
}
