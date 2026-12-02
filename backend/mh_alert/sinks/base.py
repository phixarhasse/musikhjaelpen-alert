import asyncio
from dataclasses import dataclass
from typing import Protocol

from ..models import Settings, Tier


@dataclass
class Alert:
    """A fully resolved alert, ready to be shown/played."""

    id: int
    name: str
    amount: int | None
    total: int | None
    text: str
    chat_text: str
    gif_url: str | None
    sound_url: str | None
    volume: float
    duration_ms: int
    tier: Tier
    is_test: bool
    started_at: float = 0.0

    def overlay_payload(self, settings: Settings, remaining_ms: int | None = None) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "gif_url": self.gif_url,
            "sound_url": self.sound_url if remaining_ms is None else None,
            "volume": self.volume,
            "duration_ms": remaining_ms if remaining_ms is not None else self.duration_ms,
            "style": settings.overlay.model_dump(),
        }

    def summary(self) -> dict:
        return {
            "id": self.id, "name": self.name, "amount": self.amount, "total": self.total,
            "text": self.text, "gif_url": self.gif_url, "tier": self.tier.name,
            "duration_ms": self.duration_ms, "is_test": self.is_test, "started_at": self.started_at,
        }


class Sink(Protocol):
    """An output that reacts to alerts (Twitch chat, Hue lights, …).

    Sinks must never raise into the dispatcher and should not block; they are called
    in their own task with a timeout.
    """

    name: str

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def reconfigure(self, settings: Settings) -> None: ...
    async def on_alert(self, alert: Alert, settings: Settings) -> None: ...
    async def on_skip(self) -> None: ...
    def status(self) -> dict: ...


async def run_safely(coro, timeout: float, logger, what: str) -> None:
    try:
        await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("%s timed out after %.0fs", what, timeout)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("%s failed", what)
