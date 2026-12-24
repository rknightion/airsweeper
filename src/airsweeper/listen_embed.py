"""Optional text-only enrichment of the search replica."""

import hashlib
import http.client
import importlib
import json
import math
import re
from decimal import Decimal
from itertools import batched
from urllib.parse import urlsplit

from airsweeper import telemetry
from airsweeper.listen_search import activity


def prose(text: str) -> bool:
    # Conservative English prose gate. Refuse a whole message on any digits,
    # codes, URLs, routing punctuation or embedded uppercase identifiers.
    if not 16 <= len(text) <= 4096 or not re.fullmatch(
        r"[A-Za-z]+(?:[,.!?]? [a-z]+){3,}[.!?]?", text
    ):
        return False
    if not text[1:].islower() or any(len(word) > 22 for word in text.split()):
        return False
    return bool(
        {
            "and",
            "are",
            "for",
            "from",
            "have",
            "please",
            "the",
            "there",
            "this",
            "that",
            "with",
            "will",
        }
        & set(text.lower().split())
    )


def request(settings, texts):
    url = urlsplit(settings["address"])
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.query
        or url.fragment
        or url.username
    ):
        raise ValueError("invalid endpoint")
    client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = client(url.hostname, url.port, timeout=60)
    try:
        conn.request(
            "POST",
            url.path.rstrip("/") + "/embeddings",
            json.dumps(
                {
                    "model": settings["model"],
                    "dimensions": settings["dimensions"],
                    "input": texts,
                }
            ),
            {"Content-Type": "application/json", **settings.get("headers", {})},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("embedding request failed")
        rows = sorted(json.loads(response.read(8 * 1024 * 1024))["data"], key=lambda r: r["index"])
        if len(rows) != len(texts):
            raise ValueError("missing vectors")
        for i, row in enumerate(rows):
            values = row["embedding"]
            if (
                row["index"] != i
                or len(values) != settings["dimensions"]
                or not all(math.isfinite(v) for v in values)
            ):
                raise ValueError("invalid vector")
        return [v["embedding"] for v in rows]
    finally:
        conn.close()


def embed(pg, settings, execute):
    model = settings["model"]
    dims = int(settings["dimensions"])
    limit = int(settings["tokens_per_day"])
    price = Decimal(str(settings["price_per_million"]))
    if not 1 <= dims <= 16000 or limit <= 0 or not price.is_finite() or price < 0:
        raise ValueError("invalid embedding limits")
    encode = (
        importlib.import_module("tiktoken")
        .get_encoding(settings.get("encoding", "cl100k_base"))
        .encode_ordinary
    )
    count = tokens = written = 0
    # Keep a single sender. A committed reservation survives a failed or
    # interrupted HTTP request, so an uncertain bill cannot exceed the cap.
    if not pg.execute("SELECT pg_try_advisory_lock(119323302)").fetchone()[0]:
        raise RuntimeError("another embedding job is active")
    try:
        if execute:
            # Even a conflicting insert advances the smallint identity.
            row = pg.execute(
                "SELECT id FROM radio.embedding_model WHERE name=%s AND dimensions=%s",
                (model, dims),
            ).fetchone()
            if row is None:
                row = pg.execute(
                    """INSERT INTO radio.embedding_model(name,dimensions) VALUES(%s,%s)
                    ON CONFLICT(name,dimensions) DO UPDATE SET name=excluded.name RETURNING id""",
                    (model, dims),
                ).fetchone()
            model_id = row[0]
        with pg.cursor("prose", withhold=True) as cur, telemetry.queued():
            with pg.transaction():
                cur.execute(
                    """SELECT DISTINCT d.text FROM radio.document d JOIN radio.event ev ON d.event_id=ev.id
                  WHERE ev.kind='message' AND ev.checked='passed' AND NOT ev.encrypted
                  AND NOT EXISTS (SELECT FROM radio.position p WHERE p.event_id=ev.id)
                  AND NOT EXISTS (SELECT FROM radio.embedding e JOIN radio.embedding_model m ON e.model=m.id
                  WHERE m.name=%s AND m.dimensions=%s AND e.text_hash=d.text_hash) ORDER BY 1""",
                    (model, dims),
                )
            idle = True
            for group in batched(cur, 64, strict=False):
                idle = False
                with activity("embed") as totals:
                    totals[0] = len(group)
                    selected = []
                    for (text,) in group:
                        if not prose(text):
                            continue
                        n = len(encode(text))
                        count += 1
                        tokens += n
                        if (
                            execute
                            and n <= limit
                            and pg.execute(
                                """INSERT INTO radio.budget AS b VALUES((now() AT TIME ZONE 'UTC')::date,%s)
                           ON CONFLICT(day) DO UPDATE SET tokens=b.tokens+excluded.tokens
                           WHERE b.tokens+excluded.tokens<=%s RETURNING tokens""",
                                (n, limit),
                            ).fetchone()
                        ):
                            selected.append(text)
                    if not selected:
                        continue
                    vectors = request(settings, selected)
                    with pg.transaction():
                        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
                        saved = 0
                        for text, vec in zip(selected, vectors, strict=True):
                            key = hashlib.sha256(text.encode()).hexdigest()
                            saved += pg.execute(
                                """INSERT INTO radio.embedding SELECT %s,%s,%s::halfvec
                                WHERE EXISTS (SELECT FROM radio.document WHERE text_hash=%s)
                                ON CONFLICT DO NOTHING""",
                                (key[:32], model_id, json.dumps(vec, allow_nan=False), key[:32]),
                            ).rowcount
                    written += saved
                    totals[1] = saved
    finally:
        pg.execute("SELECT pg_advisory_unlock(119323302)")
    if idle:
        with activity("embed"):
            pass
    cost = price * tokens / 1000000
    print(
        "distinct",
        count,
        "tokens",
        tokens,
        "estimated cost",
        format(cost, "f"),
        "written",
        written,
        flush=True,
    )
