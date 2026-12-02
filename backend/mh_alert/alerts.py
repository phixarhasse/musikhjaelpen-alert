"""Persistent alert queue and dispatcher: plays one alert at a time, in order, with cooldown."""

import asyncio
import logging
import random
import re
import time
from typing import Callable
from urllib.parse import quote

from .db import AlertRow, Database
from .hub import OverlayHub
from .media import MediaLibrary
from .models import Settings, Tier
from .sinks.base import Alert, Sink, run_safely

log = logging.getLogger("alerts")

SINK_TIMEOUT = 30.0
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def format_kr(value: int | None) -> str:
    if value is None:
        return "?"
    return f"{value:,}".replace(",", " ")


def render(template: str, values: dict[str, str]) -> str:
    """Replaces {name}-style placeholders; unknown placeholders are left untouched."""
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def pick_tier(tiers: list[Tier], amount: int | None) -> Tier:
    if not tiers:
        return Tier()
    ordered = sorted(tiers, key=lambda t: t.min_amount)
    value = amount or 0
    chosen = ordered[0]
    for tier in ordered:
        if value >= tier.min_amount:
            chosen = tier
    return chosen


class AlertManager:
    def __init__(
        self,
        db: Database,
        media: MediaLibrary,
        hub: OverlayHub,
        get_settings: Callable[[], Settings],
        get_goal: Callable[[], int | None] = lambda: None,
        sinks: list[Sink] | None = None,
    ):
        self.db = db
        self.media = media
        self.hub = hub
        self.get_settings = get_settings
        self.get_goal = get_goal
        self.sinks: list[Sink] = sinks or []
        self.current: Alert | None = None
        self._wake = asyncio.Event()
        self._skip = asyncio.Event()
        self._gif_index: dict[str, int] = {}
        self._sink_tasks: set[asyncio.Task] = set()

    # --- public API -----------------------------------------------------
    def enqueue(self, name: str | None, amount: int | None, total: int | None,
                donation_key: str | None = None, is_test: bool = False) -> int:
        alert_id = self.db.enqueue_alert(name, amount, total, donation_key, is_test)
        self._wake.set()
        return alert_id

    def replay(self, alert_id: int) -> int | None:
        row = self.db.get_alert(alert_id)
        if row is None:
            return None
        return self.enqueue(row.name, row.amount, row.total, None, is_test=True)

    def skip(self) -> bool:
        if self.current is None:
            return False
        self._skip.set()
        return True

    def clear(self) -> int:
        return self.db.clear_queue()

    def wake(self) -> None:
        self._wake.set()

    # --- resolution -----------------------------------------------------
    def build(self, row: AlertRow, settings: Settings) -> Alert:
        tier = pick_tier(settings.tiers, row.amount)
        name = row.name or settings.anonymous_name
        values = {
            "name": name,
            "amount": format_kr(row.amount),
            "total": format_kr(row.total),
            "goal": format_kr(self.get_goal()),
        }
        template = tier.text if row.amount is not None else tier.text_hidden_amount
        return Alert(
            id=row.id,
            name=name,
            amount=row.amount,
            total=row.total,
            text=render(template, values),
            chat_text=render(tier.twitch_message, values).strip(),
            gif_url=self._pick_gif(tier),
            sound_url=f"/media/sounds/{quote(tier.sound)}"
            if tier.sound and self.media.path("sounds", tier.sound) else None,
            volume=tier.volume,
            duration_ms=int(tier.duration_seconds * 1000),
            tier=tier,
            is_test=row.is_test,
        )

    def _pick_gif(self, tier: Tier) -> str | None:
        available = [g for g in tier.gifs if self.media.path("gifs", g)]
        if not available:
            return None
        if tier.gif_order == "random":
            choice = random.choice(available)
        else:
            index = self._gif_index.get(tier.id, 0) % len(available)
            self._gif_index[tier.id] = index + 1
            choice = available[index]
        return f"/media/gifs/{choice}"

    # --- overlay --------------------------------------------------------
    async def send_current_to(self, ws) -> None:
        """Called when an overlay (re)connects mid-alert so it shows the rest of it."""
        alert = self.current
        if alert is None:
            return
        remaining = int(alert.duration_ms - (time.time() - alert.started_at) * 1000)
        if remaining > 500:
            await self.hub.send(ws, {"type": "alert", "alert": alert.overlay_payload(self.get_settings(), remaining)})

    # --- dispatcher -----------------------------------------------------
    async def run(self) -> None:
        log.info("Alert dispatcher started")
        while True:
            try:
                await self._step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Alert dispatcher error; continuing")
                self.current = None
                await asyncio.sleep(1)

    async def _wait_wake(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    async def _step(self) -> None:
        settings = self.get_settings()
        if settings.alerts_paused:
            await self._wait_wake(1.0)
            return
        row = self.db.next_queued_alert()
        if row is None:
            await self._wait_wake(5.0)
            return

        try:
            alert = self.build(row, settings)
            await self.play(alert, settings)
        except asyncio.CancelledError:
            raise  # an interrupted alert stays "playing" and is replayed after a restart
        except Exception:
            # Don't let one broken alert block the queue or be retried forever.
            log.exception("Alert #%d failed; skipping it", row.id)
            self.current = None
            self.db.set_alert_status(row.id, "skipped")
            return
        await self._cooldown(settings.cooldown_seconds)

    async def _cooldown(self, seconds: float) -> None:
        """Waits between alerts, but stops early when alerts are paused."""
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            if self.get_settings().alerts_paused:
                return
            await asyncio.sleep(min(remaining, 0.25))

    async def play(self, alert: Alert, settings: Settings) -> None:
        self.db.set_alert_status(alert.id, "playing")
        alert.started_at = time.time()
        self.current = alert
        self._skip.clear()
        log.info("Playing alert #%d: %s", alert.id, alert.text)

        await self.hub.broadcast({"type": "alert", "alert": alert.overlay_payload(settings)})
        sink_tasks = [
            asyncio.create_task(run_safely(sink.on_alert(alert, settings), SINK_TIMEOUT, log, f"{sink.name} sink"))
            for sink in self.sinks
        ]

        skipped = False
        try:
            await asyncio.wait_for(self._skip.wait(), timeout=alert.duration_ms / 1000)
            skipped = True
        except asyncio.TimeoutError:
            pass

        if skipped:
            log.info("Alert #%d skipped", alert.id)
            for sink in self.sinks:
                await run_safely(sink.on_skip(), 5, log, f"{sink.name} skip")
        await self.hub.broadcast({"type": "hide", "id": alert.id, "skipped": skipped})
        self.db.set_alert_status(alert.id, "skipped" if skipped else "done")
        self.current = None
        # Sinks keep running in the background (e.g. a long light effect) but never block the queue.
        for task in sink_tasks:
            if task.done():
                continue
            self._sink_tasks.add(task)
            task.add_done_callback(self._sink_tasks.discard)
