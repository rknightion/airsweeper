"""Read-only, opt-in reports and private satellite images. No live store access."""

import hashlib
import io
import json
import os
import stat
import threading
from sqlite3 import Error

from PIL import Image
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from airsweeper import listen_sondes, listen_store
from airsweeper.web import conversations, message_feed

_FIELDS = {
    "frame",
    "latitude",
    "longitude",
    "altitude m",
    "speed",
    "course",
    *(f"{key} {unit}" for key, unit in listen_sondes.UNITS.items()),
}


def _item(row):
    utc, hz, mode, check, body, picture = row
    if (
        mode not in message_feed.CHECKS
        or message_feed.CHECKS[mode] != check
        or listen_store._stamp(utc) != utc
        or type(hz) is not int
        or not 0 < hz <= 10**13
    ):
        return None
    fields = json.loads(body, object_pairs_hook=message_feed._unique)
    if (
        not isinstance(fields, dict)
        or not fields
        or not all(message_feed._number(v) for v in fields.values())
    ):
        return None
    if mode in message_feed.PICTURES:
        if (
            not message_feed.PNG.fullmatch(picture)
            or set(fields) != {"width", "height", "frames_in_run"}
            or fields["frames_in_run"] < 3
        ):
            return None
    elif picture is not None:
        return None
    elif mode in message_feed.SIGNALLING:
        if not any(set(fields) == set(names) for names in message_feed.SIGNALLING[mode].values()):
            return None
    elif fields.keys() - ({"octets"} if mode == "sat-telemetry" else _FIELDS):
        return None
    return {
        "utc": utc,
        "hz": hz,
        "mode": mode,
        "check": check,
        "fields": fields,
        "picture": picture,
    }


def _list(db, filters, params, limit):
    rows = db.execute(
        f"""SELECT at_utc,hz,mode,check_kind,readings,picture FROM reports p
        WHERE {filters} ORDER BY at_utc DESC,rowid DESC LIMIT ?""",
        (*params, limit),
    )
    return [item for row in rows if (item := _item(row))]


def _picture(db, root, name):
    if not root or not message_feed.PNG.fullmatch(name) or not db:
        raise FileNotFoundError
    items = _list(db, "picture=?", [name], 1)
    if not items or root.resolve() != root.absolute():
        raise FileNotFoundError
    # Never reopen a checked pathname. Bound both compressed and decoded sizes
    # and return pixels only, without ancillary chunks or trailing bytes.
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not message_feed.private(os.fstat(fd)):
            raise FileNotFoundError
        child = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(child, "rb") as stream:
        info = os.fstat(child)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not message_feed.private(info):
            raise FileNotFoundError
        if info.st_size > 32 * 1024 * 1024:
            raise FileNotFoundError
        data = stream.read(info.st_size + 1)
    if len(data) > 32 * 1024 * 1024 or hashlib.sha256(data).hexdigest() + ".png" != name:
        raise FileNotFoundError
    fields = items[0]["fields"]
    with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
        if (
            image.size != (fields["width"], fields["height"])
            or image.width * image.height > 24_000_000
            or getattr(image, "is_animated", False)
        ):
            raise FileNotFoundError
        image.verify()
    with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
        clean = image.convert("RGB")
        clean.info.clear()
        output = io.BytesIO()
        clean.save(output, "PNG")
    return Response(output.getvalue(), media_type="image/png")


def routes(folder):
    """Capture explicit server settings once, independent of Conversations."""
    feed = os.getenv("AIRSWEEPER_MESSAGES")
    directory = os.getenv("AIRSWEEPER_PICTURES")
    root = folder.root / directory if directory else None
    rendering = threading.Lock()

    def handle(request):
        if not feed:
            return JSONResponse(
                {"error": "Set AIRSWEEPER_MESSAGES to a private Messages snapshot."}, 404
            )
        try:
            filters, params = conversations._filters(
                {k: request.query_params.get(k, "") for k in ("type", "from", "to", "low", "high")}
            )
        except ValueError, OverflowError:
            return JSONResponse({"error": "Check the dates and frequencies."}, 400)
        try:
            with message_feed.snapshot(folder.root / feed) as db:
                if "name" in request.path_params:
                    try:
                        with rendering:
                            return _picture(db, root, request.path_params["name"])
                    except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
                        return JSONResponse({"error": "Picture unavailable."}, 404)
                items = _list(db, filters, params, 50) if db else []
                pictures = (
                    _list(db, filters + " AND picture IS NOT NULL", params, 8)
                    if db and root
                    else []
                )
                for item in items:
                    del item["picture"]
                return JSONResponse({"items": items, "pictures": pictures})
        except OSError, Error, ValueError, TypeError, OverflowError, RecursionError:
            return JSONResponse(
                {"error": "Messages snapshot unavailable. Check the private feed."}, 503
            )

    paths = [Route("/api/messages", handle), Route("/api/messages/pictures/{name}", handle)]
    return paths, {"messages": True} if feed else {}
