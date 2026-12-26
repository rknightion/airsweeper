"""Routes, checks on who may ask, and the static files."""

from __future__ import annotations

import ipaddress
import os
import shutil
import tarfile
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from airsweeper import packs
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config
from airsweeper.maintain import cut
from airsweeper.model import FOUND_BY, NAMED_BY
from airsweeper.sigmf import RecordingError, meta_path, read_meta
from airsweeper.storage import Folder
from airsweeper.web import conversations
from airsweeper.web.queries import LEVELS, SORTS, NotFound, Queries, meta_row

STATIC = Path(__file__).parent / "static"
LOCAL = {"localhost", "127.0.0.1", "::1"}
CUT_BYTES = 100_000_000
HEADERS = {
    "content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self';"
    " frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}


class BadRequest(ValueError):
    pass


def host_name(header: str) -> str:
    """The name in a Host header, without its port."""
    if header.startswith("["):
        return header[1:].split("]", 1)[0].lower()
    return header.rsplit(":", 1)[0].lower() if header.count(":") == 1 else header.lower()


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _same_machine(request: Request) -> bool:
    """Whether the connection itself is local. The Host header proves nothing: the other side writes it."""
    peer = request.client.host if request.client else ""
    if not _is_address(peer) or not ipaddress.ip_address(peer).is_loopback:
        return False
    return host_name(request.headers.get("host", "")) in LOCAL


class Guard:
    """Refuses names that were not configured, which stops other web sites from reading the page."""

    def __init__(self, app: ASGIApp, hosts: tuple[str, ...]) -> None:
        self.app = app
        self.hosts = {host.lower() for host in hosts} | LOCAL

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        name = host_name(Request(scope).headers.get("host", ""))
        if name not in self.hosts and not _is_address(name):
            refused = {
                "error": "this host name is not allowed; add it to [web] hosts in config.toml"
            }
            await JSONResponse(refused, 403)(scope, receive, send)
            return

        async def with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                extra = [(k.encode(), v.encode()) for k, v in HEADERS.items()]
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        await self.app(scope, receive, with_headers)


def _number(request: Request, name: str, default: float = 0, most: float = 1e13) -> float:
    text = request.query_params.get(name)
    if not text:
        return default
    try:
        value = float(text)
    except ValueError as error:
        raise BadRequest(f"{name} must be a number") from error
    if not 0 <= value <= most:
        raise BadRequest(f"{name} must be from 0 to {most:g}")
    return value


def _word(request: Request, name: str, allowed: tuple[str, ...] | None = None) -> str:
    text = request.query_params.get(name, "")
    if text and allowed is not None and text not in allowed:
        raise BadRequest(f"{name} must be one of {', '.join(allowed)}")
    return text


def create_app(folder: Folder, config: Config) -> Starlette:
    cutting = threading.Lock()
    plan = packs.bandplan(config.country, config.bandplan_file(folder.root))

    def answer(work: Callable[[Queries, Request], Any]) -> Callable[[Request], Response]:
        def handle(request: Request) -> Response:
            queries = Queries(folder, config, plan)
            try:
                return JSONResponse(work(queries, request))
            except BadRequest as error:
                return JSONResponse({"error": str(error)}, 400)
            except NotFound as error:
                return JSONResponse({"error": str(error)}, 404)
            finally:
                queries.close()

        return handle

    def signals(q: Queries, r: Request) -> Any:
        return q.signals(
            low=int(_number(r, "low")),
            high=int(_number(r, "high")),
            type_id=_word(r, "type"),
            certainty=_word(r, "certainty", LEVELS),
            kind=_word(r, "kind", ("signal", "interference", "artefact", "suspect")),
            group=int(_number(r, "group")),
            found=_word(r, "found", tuple(FOUND_BY)),
            basis=_word(r, "basis", tuple(NAMED_BY)),
            sort=_word(r, "sort", tuple(SORTS)) or "frequency",
            limit=int(_number(r, "limit", 500, 5000)),
            offset=int(_number(r, "offset")),
            check_prefix=_word(r, "prefix", ("1",)) == "1",
        )

    def recordings(q: Queries, r: Request) -> Any:
        return q.recordings(
            int(_number(r, "low")),
            int(_number(r, "high")),
            _word(r, "state"),
            int(_number(r, "limit", 500, 5000)),
            int(_number(r, "offset")),
        )

    def waterfall(q: Queries, r: Request) -> Any:
        return q.waterfall(
            r.path_params["recording"],
            int(_number(r, "low")),
            int(_number(r, "high")),
            max(2, int(_number(r, "columns", 800, 4000))),
        )

    def make_cut(request: Request) -> Response:
        if not (config.web.share_samples or _same_machine(request)):
            refused = (
                "samples are only given to a browser on the same machine, and a container cannot"
                " tell which one that is; see share_samples under [web] in config.toml"
            )
            return JSONResponse({"error": refused}, 403)
        queries = Queries(folder, config, plan)
        try:
            row = meta_row(queries, int(_number(request, "recording")))
            low, high = int(_number(request, "low")), int(_number(request, "high"))
            start = _number(request, "start")
            seconds = _number(request, "seconds", row["seconds"])
            if not high - low > 0 or high > 1e11:
                raise BadRequest("low and high must give a range in Hz")
            if row["state"] == "removed":
                raise NotFound("the samples of this recording were removed")
            if 1.6 * (high - low) * 8 * min(seconds, row["seconds"]) > CUT_BYTES:
                raise BadRequest(
                    "this cut would be over 100 MB; choose a narrower range or less time"
                )
            meta = read_meta(meta_path(folder.recordings, row["name"]))
        except BadRequest as error:
            return JSONResponse({"error": str(error)}, 400)
        except (NotFound, RecordingError) as error:
            return JSONResponse({"error": str(error)}, 404)
        finally:
            queries.close()
        if not cutting.acquire(blocking=False):
            return JSONResponse({"error": "another cut is being made; try again soon"}, 409)
        work = Path(tempfile.mkdtemp(prefix="airsweeper-cut-"))
        try:
            catalogue = Catalogue(folder.catalogue, readonly=True)
            try:
                made = cut(folder, meta, low, high, work, start, seconds, catalogue)
            finally:
                catalogue.close()
            packed = work / f"{made.name}.tar"
            with tarfile.open(packed, "w") as tar:
                for path in (work / made.file, meta_path(work, made.name)):
                    tar.add(path, path.name)
        except ValueError as error:
            shutil.rmtree(work, ignore_errors=True)
            return JSONResponse({"error": str(error)}, 400)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        finally:
            cutting.release()
        done = BackgroundTask(shutil.rmtree, work, ignore_errors=True)
        return FileResponse(
            packed, media_type="application/x-tar", filename=packed.name, background=done
        )

    from airsweeper.web import messages

    message_routes, options = messages.routes(folder)
    routes = [
        *conversations.routes(folder, config.web),
        *message_routes,
        Route("/api/status", answer(lambda q, _: {**q.status(), **options})),
        Route("/api/signals", answer(signals)),
        Route("/api/signals/{id:int}", answer(lambda q, r: q.signal(r.path_params["id"]))),
        Route(
            "/api/groups",
            answer(
                lambda q, r: q.groups(
                    int(_number(r, "limit", 100, 1000)), int(_number(r, "offset"))
                )
            ),
        ),
        Route("/api/recordings", answer(recordings)),
        Route("/api/recordings/{id:int}", answer(lambda q, r: q.recording(r.path_params["id"]))),
        Route(
            "/api/bands",
            answer(lambda q, r: q.bands(int(_number(r, "low")), int(_number(r, "high")))),
        ),
        Route("/api/slices", answer(lambda q, _: q.slices())),
        Route(
            "/api/spectrum",
            answer(
                lambda q, r: q.spectrum(
                    int(_number(r, "low")),
                    int(_number(r, "high")),
                    max(10, int(_number(r, "points", 2000, 8000))),
                )
            ),
        ),
        Route(
            "/api/quiet/{recording:int}", answer(lambda q, r: q.quiet(r.path_params["recording"]))
        ),
        Route("/api/waterfall/{recording:int}", answer(waterfall)),
        Route("/api/detectors", answer(lambda q, _: q.detectors())),
        Route("/api/cut", make_cut),
        Mount("/", StaticFiles(directory=STATIC, html=True)),
    ]
    return Starlette(routes=routes, middleware=[Middleware(Guard, hosts=config.web.hosts)])


def serve(folder: Folder, config: Config) -> None:
    listen = os.environ.get("AIRSWEEPER_LISTEN") or config.web.listen
    shown = "127.0.0.1" if listen in ("0.0.0.0", "::") else listen
    print(f"the page is at http://{shown}:{config.web.port}/", flush=True)
    uvicorn.run(
        create_app(folder, config),
        host=listen,
        port=config.web.port,
        log_level="warning",
        access_log=False,
        server_header=False,
    )
