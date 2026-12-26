"""Find the checked message that matched beyond the conversation's display limit."""

import pytest

from airsweeper import listen_feed, listen_store
from tests.test_web_conversations import API, _client

MATCH_MARKUP = "<i>tailmarker filterprobe</i>"
MATCH = f"{'prefix ' * 80}{MATCH_MARKUP}{' suffix' * 80}"
TRANSCRIPT = "transcriptonly"


def message_store(folder):
    path = folder / "listen.db"
    call = {
        "mode": "dmr",
        "slot": 1,
        "frequency_hz": 440000000,
        "utc": "2025-01-01T09:00:00Z",
        "seconds": 2,
        "source": "alpha",
        "destination": "42",
        "group": True,
        "status": "audio",
        "recording": "scene",
    }
    message = {
        "mode": "data",
        "frequency_hz": call["frequency_hz"],
        "recording": call["recording"],
        "passed": True,
        "check": "synthetic",
    }
    with listen_store.run(path, {}) as (db, run):
        listen_store.write(
            db,
            run,
            folder,
            [
                ("calls", call),
                ("calls", dict(call, source="beta", utc="2025-01-01T09:00:03Z")),
                *(
                    (
                        "messages",
                        dict(
                            message,
                            utc=f"2025-01-01T09:00:01.{i:03d}Z",
                            decoded={"text": "filterprobe" if i == 0 else f"marker {i:03d}"},
                        ),
                    )
                    for i in range(100)
                ),
                (
                    "messages",
                    dict(message, utc="2025-01-01T09:00:04Z", decoded={"text": MATCH, "slot": 1}),
                ),
                *(
                    (
                        "messages",
                        dict(
                            message,
                            utc=utc,
                            decoded={"text": f"tailmarker {marker}"},
                            **changes,
                        ),
                    )
                    for marker, utc, changes in (
                        ("otherrecording", "2025-01-01T09:00:03.1Z", {"recording": "other"}),
                        ("wrongslot", "2025-01-01T09:00:03.2Z", {"slot": 2}),
                        ("unchecked", "2025-01-01T09:00:03.3Z", {"passed": False}),
                        ("encrypted", "2025-01-01T09:00:03.4Z", {}),
                        ("outsidecall", "2025-01-01T09:00:02.5Z", {}),
                        ("otherchannel", "2025-01-01T09:00:03.6Z", {"frequency_hz": 441000000}),
                    )
                ),
            ],
        )
        # Also exercise the reader's guard against encrypted rows already in a store.
        db.execute("UPDATE messages SET encrypted=1 WHERE text='tailmarker encrypted'")
        db.execute(f"CREATE VIEW transcript_document AS SELECT 2 AS call,'{TRANSCRIPT}' AS text")
    return path


def check_message_matches(client):
    def search(**params):
        reply = client.get(API, params=params)
        assert reply.status_code == 200, reply.text
        return reply.json()["items"]

    [ordinary] = search()
    assert ordinary["more_messages"]
    assert [m["text"] for m in ordinary["messages"]] == [
        "filterprobe",
        *(f"marker {i:03d}" for i in range(1, 100)),
    ]
    assert not ordinary.get("message_match")

    [late] = search(words=" TAILMARKER ")
    assert late.get("message_match") is not None, "Matching message beyond the first 100 is missing"
    match = late["message_match"]
    assert match["utc"] == "2025-01-01T09:00:04.000000Z" and match["mode"] == "data"
    assert MATCH_MARKUP in match["text"] and len(match["text"]) < len(MATCH)
    assert late["id"] == ordinary["id"]
    assert late["messages"] == ordinary["messages"] and late["more_messages"]
    [filtered] = search(words="filterprobe", radio="beta")
    assert MATCH_MARKUP in filtered["message_match"]["text"]

    [visible] = search(words="filterprobe")
    assert not visible.get("message_match")
    [transcript] = search(words=TRANSCRIPT)
    assert not transcript.get("message_match")
    for marker in (
        "otherrecording",
        "wrongslot",
        "unchecked",
        "encrypted",
        "outsidecall",
        "otherchannel",
    ):
        assert search(words=marker) == [], marker


@pytest.mark.parametrize("published", [False, True], ids=["local", "feed"])
def test_conversation_message_match(tmp_path, published):
    path = message_store(tmp_path)
    if published:
        feed = tmp_path / "feed.db"
        listen_feed.publish(path, feed, tmp_path)
        path = feed
    with _client(tmp_path, conversation_database=path.name) as client:
        check_message_matches(client)
