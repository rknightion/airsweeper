"""Shared read positions for the owner's searches."""

from airsweeper.viewer.openapi.schema import (
    KEY,
    REC,
    SEARCH,
    UUID,
    B,
    I,
    S,
    T,
    arr,
    either,
    enum,
    nullable,
    obj,
    op,
    ref,
    response,
)

_NAME = S | {"minLength": 1, "maxLength": 120}
_MATCH = {"key": KEY, "rec": REC}
SCHEMAS = {
    "FollowReport": obj(
        loading=B,
        refreshed=nullable(T),
        name=_NAME,
        marker=S,
        marked=nullable(T),
        last=nullable(T),
        new=I,
        calls=I,
        late=I,
        participants=arr(
            obj(id=S, scheme=S, value=S, name=nullable(S), optional={"stored": nullable(S)})
        )
        | {"maxItems": 12},
        total_participants=I,
        week=arr(obj(date=S | {"format": "date"}, count=I)) | {"minItems": 7, "maxItems": 7},
        unseen_calls=I,
        audible_calls=I,
        queue=arr(obj(**_MATCH)) | {"maxItems": 100},
        items=arr(obj(**_MATCH, kind=S, t=T, late=B)) | {"maxItems": 20},
    ),
}

OPERATIONS = {
    "GET /follows": op(
        obj(
            follows=arr(obj(id=UUID, name=_NAME, optional={"unread": nullable(I)}))
            | {"maxItems": 50}
        ),
        query={"counts": enum("1")},
        description="Supply counts=1 for unread totals. A null count did not finish within the overview budget.",
    ),
    "POST /follows": op(
        obj(id=UUID),
        status=201,
        body=obj(name=_NAME, optional=SEARCH | {"filter": either(ref("Filter"), S)}),
        description="Supply a non-empty search. The owner can follow up to 50 searches.",
    ),
    "GET /follows/{id}": op(
        ref("FollowReport"),
        query={"queue_offset": I | {"minimum": 0, "maximum": 999999999}, "marker": S, "days": S},
        description="Week counts use UTC unless days names an IANA time zone. "
        "For the next 100 calls supply queue_offset with the first report's marker. "
        "Reading leaves the shared position unchanged. Late imports predate the last mark. "
        "Use rec as the recording parameter for playback.",
    ),
    "POST /follows/{id}/seen": op(
        obj(marked=T),
        body=obj(marker=S),
        responses={
            "409": response(ref("Error"), description="Stale snapshot. Refresh the report."),
            "410": response(ref("Error"), description="Expired marker. Refresh the report."),
        },
    ),
    "DELETE /follows/{id}": op(obj()),
}

_ALERT_WHEN = enum("match", "identity", "group", "protocol", "rare", "word", "pause", "similar")
_ALERT_OPTIONS = {
    "word": S | {"minLength": 1, "maxLength": 500},
    "minutes": I | {"minimum": 1, "maximum": 525600},
    "group": UUID,
}
_DRAFT = {
    **_ALERT_OPTIONS,
    "when": _ALERT_WHEN,
    "source": obj(key=KEY, recording=REC),
    "search": obj(optional=SEARCH | {"filter": either(ref("Filter"), S)}),
}
_EXAMPLES = arr(
    obj(key=KEY, recording=REC, kind=S, t=T, freq_hz=I, type=nullable(S), first=arr(S))
) | {"maxItems": 5}
SCHEMAS |= {
    "AlertSummary": obj(marker=UUID, count=I, items=_EXAMPLES),
    "FollowAlert": obj(
        id=UUID,
        name=_NAME,
        listed=B,
        enabled=B,
        filter=ref("Filter"),
        when=_ALERT_WHEN,
        unread=nullable(ref("AlertSummary")),
        seen=nullable(ref("AlertSummary")),
        revision=S,
        optional=_ALERT_OPTIONS | {"snoozed_until": T},
    ),
}
OPERATIONS |= {
    "GET /alerts": op(
        obj(
            alerts=arr(ref("FollowAlert")),
            writable=B,
            loading=B,
            refreshed=nullable(T),
            delivery=nullable(obj(targets=I, queued=I, retrying=I)),
        )
    ),
    "POST /alerts/test": op(obj(), body=obj()),
    "GET /alerts/count": op(obj(unread=I)),
    "POST /alerts/preview": op(
        obj(token=S, count=I, items=_EXAMPLES),
        body=either(
            obj(name=_NAME, optional=_DRAFT),
            obj(follow=UUID, optional=_DRAFT),
            obj(edit=UUID, revision=S, optional=_DRAFT | {"name": _NAME}),
        ),
        description="A word needs word, a pause needs minutes and similarity needs group or source. "
        "Pass a follow ID to use its filters or resume a paused alert.",
    ),
    "POST /alerts/save": op(
        obj(id=UUID),
        body=either(
            obj(name=_NAME, token=S, optional=_DRAFT),
            obj(follow=UUID, token=S, optional=_DRAFT),
            obj(edit=UUID, revision=S, token=S, optional=_DRAFT | {"name": _NAME}),
        ),
        responses={"409": response(ref("Error"), description="Preview again.")},
    ),
    "POST /alerts/{id}/seen": op(
        obj(),
        body=obj(marker=UUID),
        responses={"409": response(ref("Error"), description="Refresh the inbox.")},
    ),
    "POST /alerts/{id}/snooze": op(
        obj(),
        body=obj(revision=S, minutes=I | {"minimum": 0, "maximum": 525600}),
        responses={"409": response(ref("Error"), description="Refresh the inbox.")},
    ),
    "POST /alerts/{id}/off": op(obj(), body=obj()),
    "POST /alerts/{id}/off-if-current": op(
        obj(),
        body=obj(revision=S),
        description="Send the revision from the alert shown to the user. If an older viewer "
        "returns 404, do not fall back to the unchecked off route.",
        responses={
            "409": response(
                ref("Error"),
                description="Missing or stale revision (stale_preview). "
                "Refresh the alert. Pending work is unchanged.",
            ),
        },
    ),
    "DELETE /alerts/{id}": op(obj()),
}
