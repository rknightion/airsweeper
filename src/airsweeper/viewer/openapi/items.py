"""Item details, media, reception choices, identities and satellite pictures."""

from airsweeper.viewer.content import DMR_PRIVACY_EVIDENCE, PARTIAL_REASONS, TIERS
from airsweeper.viewer.openapi.schema import (
    ANY,
    BINARY,
    KEY,
    MARKER,
    REC,
    SEARCH,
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

TRANSCRIPT_METADATA = {
    "score": N
    | {"description": "Quality on this model's scale, not a probability of correct text."},
    "attempts": I,
    "run_started": T,
}
SEGMENT_TIMES = {
    "start": N,
    "end": N,
    "confidence": nullable(N)
    | {"description": "Model-specific segment quality. Do not compare across models."},
}
TRANSCRIPT_SEGMENTS = arr(obj(**SEGMENT_TIMES, text=S)) | {
    "description": "Start and end in seconds from the start of this call's audio."
}

_WITHIN = {"recording": REC | {"description": "Choose a recording if the key occurs in several."}}
_PLACE = {"key": KEY, "recording": REC, "t": T, "receiver": nullable(S)}
_AGE = {"loading": B, "refreshed": nullable(T)}
_PERSON = {"id": S, "scheme": S, "value": S, "name": nullable(S)}
_IDENTITY = _PERSON | {"optional": {"network": nullable(S), "stored": nullable(S)}}
_TALLY = {"events": I, "first": nullable(T), "last": nullable(T)}
_ITEM_IDENTITIES = arr(obj(**_IDENTITY, **_TALLY, roles=arr(S)))
_COUNTS = {"type": "object", "additionalProperties": I}
_STATE = enum("exact", "stale")
_PARTS = arr(ref("ItemPart"))
_AVAILABLE = enum("available")
_MISSING = obj(
    state=enum(
        "never",
        "left_out",
        "not_kept",
        "waiting",
        "removed",
        "missing",
        "damaged",
        "offline",
        "unknown",
        "not_available",
    ),
    message=S,
)
_PICTURE = {
    "key": KEY,
    "recording": REC,
    "t": T,
    "frequency": I,
    "source": S,
    "version": S,
    "channel": nullable(I),
    "width": I,
    "height": I,
    "frames": I,
    "optional": {"satellite": S, "norad": I, "elevation_deg": N, "snr_db": N},
}

SCHEMAS = {
    "ItemPart": obj(
        name=S,
        label=S,
        optional={
            "value": ANY,
            "parts": _PARTS,
            "hidden": S,
            "as": enum("time", "length", "seconds", "mhz", "hz", "db", "dbfs"),
            "unit": S,
            "says": S,
            "find": S | {"description": "Text to put in the search box."},
        },
    )
    | {"oneOf": [{"required": [key]} for key in ("value", "parts", "hidden")]},
    "FrameSpan": obj(
        start=I,
        end=I,
        name=S,
        label=S,
        group=S,
    )
    | {"description": "Half-open byte offsets in the stored frame, with a readable label."},
    "ItemSequence": obj(
        field=S,
        label=S,
        value=either(S, I, N, B),
        position_label=S,
        window_seconds=I,
        truncated=B,
        entries=arr(
            obj(
                key=KEY,
                recording=REC,
                t=T,
                snr_db=nullable(N),
                position=nullable(I),
                current=B,
            )
        ),
        gaps=arr(obj(after=nullable(I), before=nullable(I), missing=arr(I))),
    )
    | {"description": "Neighbouring frames sharing a correlation or sequence field."},
    "ItemChoices": obj(several=B | {"const": True}, items=arr(obj(**_PLACE))),
    "PartialDecode": obj(
        reason=enum(*PARTIAL_REASONS),
        optional={
            "corrected": I | {"minimum": 0},
            "fields": arr(S | {"minLength": 1})
            | {
                "minItems": 1,
                "description": "Readable field names. If absent, all fields are equally uncertain.",
            },
        },
    )
    | {
        "description": "Unverified. The payload check failed for check_failed and was absent otherwise."
    },
    "CallMetadata": obj(
        optional={
            "ctcss_hz": N,
            "dcs_code": S | {"pattern": "^[0-7]{3}$"},
            "audio_peak_dbfs": N,
            "privacy_evidence": enum(*DMR_PRIVACY_EVIDENCE),
        },
    )
    | {"description": "Recorded call metadata, subject to the item's redaction rules."},
    "CallObservation": obj(
        observed_encrypted=nullable(B),
        observed_available=nullable(B),
        restricted=B,
        historical_reason=nullable(enum("accepted_without_observations")),
    )
    | {"description": "Source observation and restriction, not a current playback verdict."},
    "ItemDetail": obj(
        optional={
            "partial_decode": ref("PartialDecode"),
            "unconfirmed": B,
            "call_metadata": ref("CallMetadata"),
            "call_observation": ref("CallObservation"),
            "key_source": nullable(S),
        },
        several=B | {"const": False},
        moved=B,
        key=KEY,
        recording=REC,
        kind=enum("call", "message", "frame", "signal"),
        type=S,
        encrypted=B,
        protection=enum(*TIERS),
        header_only=B,
        reason=nullable(S),
        copies=arr(
            obj(
                key=KEY,
                recording=REC,
                freq_hz=I,
                snr_db=nullable(N),
                tags=arr(S),
                note=B,
                favourite=B,
            )
        ),
        identities=arr(
            obj(
                **_PERSON,
                role=S,
                find=nullable(S),
                optional={"network": nullable(S), "stored": nullable(S)},
            )
        ),
        texts=arr(obj(part=S, text=nullable(S), optional={"hidden": S})),
        transcripts=arr(
            obj(
                model=nullable(S),
                version=nullable(S),
                state=enum("done", "no speech", "failed", "too_short"),
                text=nullable(S),
                optional={
                    **TRANSCRIPT_METADATA,
                    "segments": TRANSCRIPT_SEGMENTS,
                    "language": nullable(S),
                    "failure": nullable(S),
                },
            )
        ),
        corrections=arr(obj(field=S, label=S, original=ANY, corrected=ANY, at=T)),
        heard=_PARTS,
        call=_PARTS,
        signal=_PARTS,
        position=_PARTS,
        readings=_PARTS,
        source=_PARTS,
        runs=arr(_PARTS),
        raw=nullable(S | {"description": "Payload bytes in hexadecimal."}),
        spans=arr(ref("FrameSpan")),
        sequence=nullable(ref("ItemSequence")),
        checks=obj(payload=_PARTS, corrected=_PARTS, certainty=_PARTS, other=_PARTS),
        fields=_PARTS,
        setup=_PARTS,
    ),
    "ItemMedia": obj(
        audio=either(obj(state=_AVAILABLE, bytes=I, checked=B), _MISSING),
        bytes=either(obj(state=_AVAILABLE, bytes=I), _MISSING),
        samples=either(obj(state=_AVAILABLE, clips=arr(ref("Clip"))), _MISSING),
        spectrum=either(obj(state=_AVAILABLE, message=S), _MISSING),
        pictures=either(obj(state=_AVAILABLE), _MISSING),
    ),
    "Receptions": obj(
        **_AGE,
        available=B | {"const": True},
        editable=B,
        raw=B,
        recordings=I,
        receptions=I,
        transmissions=nullable(I),
        reason=nullable(enum("known", "words", "bytes", "sound")),
        decided=B,
        covered_seconds=nullable(N),
        freq_hz=I,
        items=arr(
            obj(
                **_PLACE,
                freq_hz=I,
                seconds=nullable(N),
                snr_db=nullable(N),
                level_db=nullable(N),
                preferred=B,
            )
        ),
    ),
    "IdentityActivity": obj(
        **_AGE,
        **_TALLY,
        identity=obj(**_IDENTITY),
        marker=MARKER,
        routine=I,
        hourly=arr(arr(I) | {"minItems": 24, "maxItems": 24})
        | {
            "minItems": 7,
            "maxItems": 7,
            "description": "UTC counts. Monday first; each row starts at 00:00.",
        },
        roles=_COUNTS,
        kinds=arr(
            obj(
                kind=S,
                **_TALLY,
                roles=_COUNTS,
                parts=arr(obj(what=S, **_TALLY, roles=_COUNTS)),
            )
        ),
        met=arr(obj(**_IDENTITY, **_TALLY, kinds=_COUNTS, sent=I, received=I, undirected=I)),
        entity=nullable(S),
        members=arr(obj(id=S, scheme=S, value=S, network=nullable(S))),
        writable=B,
        met_count=I,
        same_number=arr(obj(**_IDENTITY)),
        state=_STATE,
    ),
    "Picture": obj(**_PICTURE),
    "PictureRun": obj(**_PICTURE, lines=nullable(arr(obj(row=I, first=I, samples=I)))),
}

_BATCH = {"minItems": 1, "maxItems": 200}
_RESOLUTION = either(
    obj(status=enum("current", "moved"), key=KEY, recording=REC),
    obj(status=enum("gone")),
    obj(
        status=enum("ambiguous"),
        candidates=arr(ref("ItemRef")) | {"minItems": 2, "maxItems": 20},
        more=B | {"description": "Further candidates were omitted."},
    ),
)

OPERATIONS = {
    "POST /items/resolve": op(
        obj(items=arr(_RESOLUTION) | _BATCH),
        body=obj(items=arr(ref("ItemRef")) | _BATCH),
        description=(
            "One answer per saved link in order. A current link still matches in its recording. "
            "For moved, use the returned key and recording. A kept link takes precedence over "
            "matches elsewhere. Choose among ambiguous candidates. Gone means no match now."
        ),
    ),
    "GET /items/{key}": op(
        either(ref("ItemDetail"), ref("ItemChoices")),
        query=_WITHIN,
        description=(
            "If several is true, repeat with a recording from items. If moved is true, "
            "the reply gives the current key and recording for an older link."
        ),
    ),
    "GET /items/{key}/media": op(ref("ItemMedia"), query=_WITHIN),
    "GET /items/{key}/receptions": op(
        either(ref("Receptions"), obj(available=B | {"const": False})), query=_WITHIN
    ),
    "POST /items/{key}/receptions": op(
        obj(saved=B | {"const": True}),
        query=_WITHIN,
        body=obj(
            items=arr(ref("ItemRef")) | {"minItems": 2},
            choice=either(ref("ItemRef"), enum("separate", "reset")),
        ),
        description=(
            "Send just the key and recording of each reception in the order returned by GET. "
            "Give the preferred pair, separate to count each transmission, or reset to undo."
        ),
        responses={
            "409": response(ref("Error"), description="Choose a recording or reload the set.")
        },
    ),
    "GET /identities": op(
        obj(**_AGE, identities=arr(obj(**_IDENTITY, **_TALLY)), more=B, state=_STATE),
        query={"value": S},
        description="The value match ignores case. At most 500 identities are returned.",
    ),
    "GET /identities/one": op(
        ref("IdentityActivity"),
        query={
            "id": required(S | {"description": "Use scheme::value with an empty network."}),
            "from": T | {"description": "Inclusive start."},
            "to": T | {"description": "Exclusive end."},
            "marker": MARKER,
            "most": I | {"minimum": 0, "default": 20, "description": "Limit met to at most 1000."},
            "zone": S | {"default": "UTC", "description": "IANA time zone of the hourly heatmap."},
        },
        description="Use a search marker to count the same list. The full count of met is met_count.",
        responses={"410": response(ref("Error"), description="The list expired. Start again.")},
    ),
    "GET /identities/item/{key}": op(
        either(
            obj(
                several=B | {"const": False},
                identities=_ITEM_IDENTITIES,
                state=_STATE,
            ),
            obj(several=B | {"const": True}, identities=_ITEM_IDENTITIES | {"maxItems": 0}),
        ),
        query=_WITHIN,
        description="Returns up to 100 identities. If several is true, choose a recording.",
    ),
    "GET /messages/pictures": op(
        obj(
            items=arr(
                obj(
                    key=KEY,
                    recording=REC,
                    t=T,
                    frequency=I,
                    type=enum("lrpt", "hrpt"),
                    width=I,
                    height=I,
                )
            )
            | {"maxItems": 8}
        ),
        query=SEARCH | {"marker": S | {"description": "Marker from the report page, if given."}},
        description="Requires message_group reports and checked_clear true. Returns the newest "
        "matching satellite pictures independently of the report page size. Fetch pixels separately "
        "by recording and key; a listed file may be unavailable.",
    ),
    "GET /pictures": op(
        obj(
            items=arr(ref("Picture")),
            after=nullable(ref("ItemRef")),
            complete=B,
            at=T,
            through=nullable(T),
        ),
        query={"after": ref("ItemRef"), "key": KEY, "recording": REC},
        description=(
            "For the next page of up to 12 pictures send after as JSON or send both fields "
            "as separate query parameters. Stop when after is null."
        ),
    ),
    "GET /pictures/{recording}/{key}": op(
        obj(items=arr(ref("PictureRun")), complete=B, at=T),
        description="The requested picture comes first. The list stops at 64 runs.",
    ),
    "GET /pictures/{recording}/{key}/image": op(
        BINARY,
        media="image/png",
        query={
            "view": enum("colour", "light", "heat") | {"default": "colour"},
            "preview": enum("0", "1")
            | {"default": "0", "description": "1 fits within 360 by 240 pixels."},
        },
        responses={"422": response(ref("Error"), description="Invalid picture or dimensions.")},
    ),
}
