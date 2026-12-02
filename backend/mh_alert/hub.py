import asyncio
import logging
from typing import Any

from fastapi import WebSocket

log = logging.getLogger("overlay")


class OverlayHub:
    """Tracks connected overlay browser sources and pushes alert messages to them."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    @property
    def count(self) -> int:
        return len(self._clients)

    def add(self, ws: WebSocket) -> None:
        self._clients.add(ws)
        log.info("Overlay connected (%d open)", len(self._clients))

    def remove(self, ws: WebSocket) -> None:
        if ws in self._clients:
            self._clients.discard(ws)
            log.info("Overlay disconnected (%d open)", len(self._clients))

    async def send(self, ws: WebSocket, message: dict[str, Any]) -> None:
        try:
            await asyncio.wait_for(ws.send_json(message), timeout=3)
        except Exception:
            self.remove(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        clients = list(self._clients)
        if clients:
            await asyncio.gather(*(self.send(ws, message) for ws in clients))
