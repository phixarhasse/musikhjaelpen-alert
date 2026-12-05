"""FastAPI app: overlay, admin page, REST API and the background workers in one process."""

import asyncio
import ipaddress
import logging
from collections.abc import Coroutine, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.formparsers import MultiPartException
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from . import __version__
from .alerts import AlertManager
from .db import Database
from .hub import OverlayHub
from .logs import ring_buffer
from .media import KINDS, MAX_UPLOAD_BYTES, MediaError, MediaKind, MediaLibrary, MediaTooLarge
from .mh_client import MHClient, MHError
from .models import Settings
from .paths import STATIC_DIR
from .poller import Poller
from .sinks import hue as hue_module
from .sinks.hue import HueSink
from .sinks.twitch import TwitchSink

log = logging.getLogger("app")

# Multipart framing around an upload is small; anything bigger than this can be rejected unread.
_MULTIPART_OVERHEAD = 64 * 1024


def host_allowed(host_header: str, extra_hosts: Iterable[str] = ()) -> bool:
    """True if the Host header names this machine rather than an arbitrary domain.

    IP literals are always fine: DNS rebinding needs an attacker-controlled hostname. Other
    names (e.g. "mypc.local" for LAN access) must be allowed explicitly.
    """
    try:
        hostname = urlsplit(f"//{host_header}").hostname
    except ValueError:
        return False
    if not hostname:
        return False
    if hostname == "localhost" or hostname.endswith(".localhost") or hostname in extra_hosts:
        return True
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


class LocalHostGuard:
    """Rejects HTTP and WebSocket requests whose Host isn't this machine (DNS rebinding protection)."""

    def __init__(self, app: ASGIApp, extra_hosts: Iterable[str] = ()):
        self.app = app
        self.extra_hosts = {h.lower() for h in extra_hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = Headers(scope=scope).get("host", "")
            if not host_allowed(host, self.extra_hosts):
                log.warning("Rejected request for unknown host %r (use --allow-host to permit it)", host)
                if scope["type"] == "http":
                    response = JSONResponse({"detail": "Host not allowed"}, status_code=400)
                    await response(scope, receive, send)
                else:
                    await WebSocketClose(code=1008)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class RequestSizeLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return

        limit = MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD
        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit() and int(length) > limit:
            response = JSONResponse({"detail": MediaTooLarge.MESSAGE}, status_code=413)
            await response(scope, receive, send)
            return

        size = 0
        too_large = False

        async def limited_receive() -> Message:
            nonlocal size, too_large
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > limit:
                    too_large = True
                    # Multipart parsers close their temporary files on this exception.
                    raise MultiPartException(MediaTooLarge.MESSAGE)
            return message

        async def limited_send(message: Message) -> None:
            if too_large:
                if message["type"] == "http.response.start":
                    response = JSONResponse({"detail": MediaTooLarge.MESSAGE}, status_code=413)
                    await response(scope, receive, send)
                return
            await send(message)

        await self.app(scope, limited_receive, limited_send)


class Services:
    def __init__(self, data_dir: Path, mh_client: MHClient | None = None):
        self.db = Database(data_dir / "mh-alert.db")
        self.settings = self.db.load_settings()
        self.media = MediaLibrary(data_dir / "media")
        self.media.install_defaults()
        self.hub = OverlayHub()
        self.mh = mh_client or MHClient()
        self.twitch = TwitchSink(self.get_settings)
        self.hue = HueSink(self.get_settings)
        self.sinks = [self.twitch, self.hue]
        self.poller = Poller(self.db, self.mh, self.get_settings, lambda *_: self.alerts.wake())
        self.alerts = AlertManager(
            self.db, self.media, self.hub, self.get_settings,
            get_goal=lambda: self.poller.status.goal or None, sinks=self.sinks,
        )
        self._tasks: list[asyncio.Task] = []
        self._background: set[asyncio.Task] = set()

    def get_settings(self) -> Settings:
        return self.settings

    def update_settings(self, new: Settings) -> Settings:
        new.merge_secrets_from(self.settings)
        self.db.save_settings(new)
        self.settings = new
        for sink in self.sinks:
            sink.reconfigure(new)
        self.poller.wake()
        self.alerts.wake()
        return new

    def spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
        """Runs a fire-and-forget task, keeping a reference so it isn't garbage collected mid-run."""
        task = asyncio.create_task(coro, name=name)
        self._background.add(task)
        task.add_done_callback(self._background_done)
        return task

    def _background_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.error("Background task %s failed", task.get_name(), exc_info=exc)

    async def start(self) -> None:
        for sink in self.sinks:
            await sink.start()
        self._tasks = [
            asyncio.create_task(self.poller.run(), name="poller"),
            asyncio.create_task(self.alerts.run(), name="alerts"),
        ]

    async def stop(self) -> None:
        tasks = [*self._tasks, *self._background]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for sink in self.sinks:
            await sink.stop()
        await self.mh.aclose()
        self.db.close()


class TestAlertBody(BaseModel):
    name: str | None = None
    amount: int | None = Field(default=100, ge=0)


class MoneyboxBody(BaseModel):
    moneybox: str


class PauseBody(BaseModel):
    paused: bool


class HueBody(BaseModel):
    bridge_ip: str | None = None
    effect: str | None = None


def create_app(
    data_dir: Path,
    mh_client: MHClient | None = None,
    start_workers: bool = True,
    allowed_hosts: Iterable[str] = (),
) -> FastAPI:
    """`allowed_hosts`: extra hostnames (besides localhost and IP addresses) the app may be reached by."""
    services = Services(data_dir, mh_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_workers:
            await services.start()
        log.info("mh-alert %s ready", __version__)
        try:
            yield
        finally:
            await services.stop()

    app = FastAPI(title="Musikhjälpen Alert", version=__version__, lifespan=lifespan)
    app.state.services = services

    @app.middleware("http")
    async def guard_writes(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            # Block other websites from driving the local API through the user's browser.
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
        return await call_next(request)

    # Added last so it runs first, before any other handling.
    app.add_middleware(RequestSizeLimit)
    app.add_middleware(LocalHostGuard, extra_hosts=allowed_hosts)

    # --- status & settings --------------------------------------------------
    @app.get("/healthz")
    async def healthz():
        status = services.poller.status
        return {"ok": status.state != "error", "poller": status.state, "overlays": services.hub.count}

    @app.get("/api/status")
    async def status():
        current = services.alerts.current
        return {
            "version": __version__,
            "poller": services.poller.status.to_dict(),
            "paused": services.settings.alerts_paused,
            "current": current.summary() if current else None,
            "queue": [a.to_dict() for a in services.db.alerts(("queued",), limit=100)],
            "history": [a.to_dict() for a in services.db.alerts(("done", "skipped"), limit=30, newest_first=True)],
            "overlays": services.hub.count,
            "sinks": {s.name: s.status() for s in services.sinks},
        }

    @app.get("/api/settings")
    async def get_settings():
        return services.settings.masked()

    @app.put("/api/settings")
    async def put_settings(body: Settings):
        return services.update_settings(body).masked()

    @app.post("/api/moneybox/check")
    async def check_moneybox(body: MoneyboxBody):
        try:
            fundraiser = await services.mh.resolve(body.moneybox)
            entry, _ = await services.mh.get_entry(fundraiser.id)
        except MHError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            log.warning("Moneybox check failed: %r", exc)
            raise HTTPException(502, "Kunde inte nå Musikhjälpen – se loggen för detaljer") from exc
        return {"id": fundraiser.id, "slug": fundraiser.slug, "title": fundraiser.title,
                "amount": entry.amount if entry else None, "donation_count": entry.donation_count if entry else None,
                "goal": entry.goal if entry else None}

    @app.post("/api/moneybox/reset")
    async def reset_moneybox():
        try:
            fundraiser, deleted = await services.poller.reset()
        except MHError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            log.warning("Moneybox reset failed: %r", exc)
            raise HTTPException(502, "Kunde inte nå Musikhjälpen – se loggen för detaljer") from exc
        return {"id": fundraiser.id, "title": fundraiser.title, "deleted": deleted}

    @app.get("/api/logs")
    async def logs(after: int = 0):
        lines, last = ring_buffer.since(after)
        return {"lines": lines, "last": last}

    # --- alert control ------------------------------------------------------
    @app.post("/api/alerts/test")
    async def test_alert(body: TestAlertBody):
        total = services.poller.status.amount
        alert_id = services.alerts.enqueue(body.name or None, body.amount, total, is_test=True)
        return {"id": alert_id}

    @app.post("/api/alerts/skip")
    async def skip_alert():
        return {"skipped": services.alerts.skip()}

    @app.post("/api/alerts/clear")
    async def clear_queue():
        return {"cleared": services.alerts.clear()}

    @app.post("/api/alerts/pause")
    async def pause(body: PauseBody):
        new = services.settings.model_copy(deep=True)
        new.alerts_paused = body.paused
        services.update_settings(new)
        log.info("Alerts %s", "paused" if body.paused else "resumed")
        return {"paused": body.paused}

    @app.post("/api/alerts/{alert_id}/replay")
    async def replay(alert_id: int):
        new_id = services.alerts.replay(alert_id)
        if new_id is None:
            raise HTTPException(404, "Alert not found")
        return {"id": new_id}

    # --- media --------------------------------------------------------------
    @app.get("/api/media")
    async def list_media():
        return {kind: [m.to_dict() for m in services.media.list(kind)] for kind in KINDS}

    @app.post("/api/media/{kind}")
    async def upload_media(kind: MediaKind, file: UploadFile = File(...)):
        try:
            saved = await asyncio.to_thread(services.media.save, kind, file.filename or "", file.file)
        except MediaTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        except MediaError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            await file.close()
        log.info("Uploaded %s/%s", kind, saved.name)
        return saved.to_dict()

    @app.delete("/api/media/{kind}/{name}")
    async def delete_media(kind: MediaKind, name: str):
        try:
            deleted = services.media.delete(kind, name)
        except MediaError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Filen finns inte")
        return {"deleted": name}

    @app.get("/media/{kind}/{name}")
    async def media_file(kind: str, name: str):
        try:
            path = services.media.path(kind, name)
        except MediaError:
            path = None
        if path is None:
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    # --- integrations -------------------------------------------------------
    @app.post("/api/twitch/test")
    async def twitch_test():
        if not services.twitch.send("Testmeddelande från Musikhjälpen Alert 💚"):
            raise HTTPException(400, services.twitch.status()["message"])
        return {"queued": True}

    @app.post("/api/hue/discover")
    async def hue_discover():
        try:
            return {"bridges": await hue_module.discover_bridges()}
        except Exception as exc:
            log.warning("Hue discovery failed: %r", exc)
            raise HTTPException(502, "Kunde inte söka efter bryggor – se loggen för detaljer") from exc

    @app.post("/api/hue/pair")
    async def hue_pair(body: HueBody):
        ip = (body.bridge_ip or services.settings.hue.bridge_ip).strip()
        if not ip:
            raise HTTPException(400, "Ange bryggans IP-adress")
        try:
            ip = hue_module.validate_bridge_ip(ip)
            key = await hue_module.pair(ip)
        except hue_module.HueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            log.warning("Hue pairing with %s failed: %r", ip, exc)
            raise HTTPException(502, "Kunde inte nå bryggan – se loggen för detaljer") from exc
        new = services.settings.model_copy(deep=True)
        new.hue.bridge_ip = ip
        new.hue.app_key = key
        services.update_settings(new)
        log.info("Paired with Hue bridge %s", ip)
        return {"paired": True}

    @app.post("/api/hue/test")
    async def hue_test(body: HueBody):
        effect = body.effect or "flash_green"
        if effect not in hue_module.EFFECTS:
            raise HTTPException(400, "Okänd effekt")
        if not services.settings.hue.enabled:
            raise HTTPException(400, "Hue är avstängt")
        services.spawn(services.hue.run_effect(effect), name=f"hue-test-{effect}")
        return {"started": effect}

    # --- overlay websocket --------------------------------------------------
    @app.websocket("/ws/overlay")
    async def overlay_ws(ws: WebSocket):
        origin = ws.headers.get("origin")
        scheme = "https" if ws.url.scheme == "wss" else "http"
        if origin is not None and origin != f"{scheme}://{ws.headers.get('host', '')}":
            await ws.close(code=1008)
            return
        await ws.accept()
        services.hub.add(ws)
        try:
            await services.alerts.send_current_to(ws)
            while True:
                await ws.receive_text()  # keepalive pings from the overlay
        except WebSocketDisconnect:
            pass
        finally:
            services.hub.remove(ws)

    # --- frontend -----------------------------------------------------------
    index = STATIC_DIR / "index.html"
    if (STATIC_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    def spa():
        if not index.is_file():
            return JSONResponse(
                {"detail": "Frontend not built. Run `npm run build` in frontend/ (or use the Vite dev server)."},
                status_code=503,
            )
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/admin")

    @app.get("/overlay", include_in_schema=False)
    async def overlay_page():
        return spa()

    @app.get("/admin", include_in_schema=False)
    async def admin_page():
        return spa()

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        path = STATIC_DIR / "favicon.ico"
        if path.is_file():
            return FileResponse(path)
        raise HTTPException(404)

    return app
