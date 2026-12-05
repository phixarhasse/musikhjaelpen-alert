"""Detects new donations to the configured moneybox.

Strategy:
* Poll the cheap `by-id` endpoint with ETag. Nothing changed -> HTTP 304, done.
* When the total/count changes, page through the donation list (newest first) and collect
  every donation not yet stored, until reaching a page that contains an already seen one.
  Bursts between polls therefore become one alert per donation, in order, with names.
* Seen donations are stored in SQLite, so restarts never re-alert or miss donations.
* First time a moneybox is seen, existing donations are stored as a baseline without alerts.
* If the donation list keeps failing while the total grows, fall back to a single
  "total increased" alert and re-baseline once the list works again (no double alerts).
"""

import asyncio
import logging
import random
import time
from dataclasses import asdict, dataclass
from typing import Awaitable, Callable

from .db import Database
from .mh_client import Donation, Entry, Fundraiser, MHClient, MHError
from .models import Settings

log = logging.getLogger("poller")

MAX_PAGES = 40
BASELINE_PAGES = 2
FALLBACK_AFTER_FAILURES = 3


@dataclass
class PollerStatus:
    state: str = "idle"  # idle | ok | error
    moneybox: str = ""
    fundraiser_id: str | None = None
    title: str | None = None
    amount: int | None = None
    goal: int | None = None
    donation_count: int | None = None
    last_ok_at: float | None = None
    last_change_at: float | None = None
    last_error: str | None = None
    consecutive_errors: int = 0
    detected_total: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _BoxState:
    known_count: int
    amount: int
    rebaseline: bool = False
    list_failures: int = 0


# Notification only: donations and alerts are already committed before this runs.
OnDonation = Callable[[str | None, int | None, int, str | None], Awaitable[None] | None]


class Poller:
    def __init__(
        self,
        db: Database,
        client: MHClient,
        get_settings: Callable[[], Settings],
        on_donation: OnDonation,
    ):
        self.db = db
        self.client = client
        self.get_settings = get_settings
        self.on_donation = on_donation
        self.status = PollerStatus()
        self._fundraiser: Fundraiser | None = None
        self._etag: str | None = None
        self._wake = asyncio.Event()
        # Keeps a reset from interleaving with a poll that is half way through processing.
        self._lock = asyncio.Lock()

    def wake(self) -> None:
        """Poll immediately, e.g. after settings changed."""
        self._wake.set()

    async def run(self) -> None:
        log.info("Donation poller started")
        while True:
            settings = self.get_settings()
            delay = settings.poll_interval_seconds
            try:
                async with self._lock:
                    await self.tick()
                self.status.consecutive_errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # never let the loop die
                self.status.consecutive_errors += 1
                self.status.state = "error"
                self.status.last_error = str(exc) or exc.__class__.__name__
                level = logging.WARNING if isinstance(exc, (MHError,)) or self.status.consecutive_errors < 5 else logging.ERROR
                log.log(level, "Polling failed (%d in a row): %s", self.status.consecutive_errors, self.status.last_error,
                        exc_info=not isinstance(exc, (MHError,)) and self.status.consecutive_errors == 1)
                backoff = min(delay * (2 ** min(self.status.consecutive_errors, 5)), 60.0)
                delay = backoff + random.uniform(0, 1)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def reset(self) -> tuple[Fundraiser, int]:
        """Forgets everything stored about the configured moneybox; the next poll re-baselines it.

        Returns the moneybox and how many stored donations were removed.
        """
        async with self._lock:
            settings = self.get_settings()
            if not settings.moneybox.strip():
                raise MHError("Ingen bössa konfigurerad")
            fundraiser = self._fundraiser
            if fundraiser is None or self.status.moneybox != settings.moneybox:
                fundraiser = await self.client.resolve(settings.moneybox)
            deleted = self.db.forget_fundraiser(fundraiser.id)
            # Without the ETag the next poll gets a full response and stores the new baseline.
            self._etag = None
            self.status.detected_total = 0
            self.status.last_change_at = None
        log.info("Cleared stored data for %r (%d donations); storing a new baseline", fundraiser.title, deleted)
        self.wake()
        return fundraiser, deleted

    async def tick(self) -> None:
        settings = self.get_settings()
        if not settings.moneybox.strip():
            self._fundraiser = None
            self.status = PollerStatus(state="idle", last_error="Ingen bössa konfigurerad")
            return

        if self._fundraiser is None or self.status.moneybox != settings.moneybox:
            self._fundraiser = None
            self._etag = None
            self.status = PollerStatus(moneybox=settings.moneybox)
            fundraiser = await self.client.resolve(settings.moneybox)
            self._fundraiser = fundraiser
            self.status.fundraiser_id = fundraiser.id
            self.status.title = fundraiser.title
            log.info("Watching moneybox %r (%s)", fundraiser.title, fundraiser.id)

        fundraiser = self._fundraiser
        entry, etag = await self.client.get_entry(fundraiser.id, self._etag)
        if entry is not None:
            await self._process(fundraiser, entry)
        # Only remember the ETag once the change has been fully processed, so a failure
        # while fetching donations is retried on the next tick.
        self._etag = etag
        self.status.state = "ok"
        self.status.last_error = None
        self.status.last_ok_at = time.time()

    async def _process(self, fundraiser: Fundraiser, entry: Entry) -> None:
        self.status.amount = entry.amount
        self.status.goal = entry.goal
        self.status.donation_count = entry.donation_count
        if entry.title:
            self.status.title = entry.title

        state_key = f"poller:{fundraiser.id}"
        raw = self.db.kv_get(state_key)
        if raw is None:
            baseline = await self._baseline(fundraiser)
            self.db.record_poll(
                fundraiser.id, baseline,
                asdict(_BoxState(known_count=entry.donation_count, amount=entry.amount)), entry.amount,
            )
            log.info("Baseline stored: %d kr from %d donations. Waiting for new donations…", entry.amount, entry.donation_count)
            return
        state = _BoxState(**raw)

        if entry.donation_count == state.known_count and entry.amount == state.amount:
            return

        need = max(entry.donation_count - state.known_count, 0)
        try:
            new = await self._collect_new(fundraiser.id)
        except Exception as exc:
            state.list_failures += 1
            delta = entry.amount - state.amount
            if state.list_failures < FALLBACK_AFTER_FAILURES or delta <= 0:
                self.db.kv_set(state_key, asdict(state))
                raise MHError(f"Kunde inte hämta donationslistan: {exc}") from exc
            log.warning("Donation list unavailable %d times; alerting total increase of %d kr instead",
                        state.list_failures, delta)
            state.rebaseline = True
            state.list_failures = 0
            state.known_count = entry.donation_count
            state.amount = entry.amount
            self.db.record_poll(fundraiser.id, [], asdict(state), entry.amount, fallback_amount=delta)
            await self._emit(None, delta, entry.amount, None)
            self.status.last_change_at = time.time()
            return

        state.list_failures = 0
        alert_donations = not state.rebaseline
        state.rebaseline = False
        state.known_count = entry.donation_count
        state.amount = entry.amount
        inserted = self.db.record_poll(
            fundraiser.id, list(reversed(new)), asdict(state), entry.amount, alert_donations=alert_donations,
        )
        if not alert_donations:
            log.info("Donation list available again; re-baselined %d donations without alerting", len(new))
        else:
            for d in inserted:
                log.info("New donation: %s – %s kr", d.name or "(anonym)", "?" if d.amount is None else d.amount)
                self.status.detected_total += 1
                await self._emit(d.name, d.amount, entry.amount, d.key)
            if len(new) < need:
                log.warning("Donation count rose by %d but only %d new donations were found", need, len(new))

        if new:
            self.status.last_change_at = time.time()

    async def _emit(self, name: str | None, amount: int | None, total: int, key: str | None) -> None:
        result = self.on_donation(name, amount, total, key)
        if asyncio.iscoroutine(result):
            await result

    async def _baseline(self, fundraiser: Fundraiser) -> list[Donation]:
        page = 0
        donations: list[Donation] = []
        while page < BASELINE_PAGES:
            result = await self.client.get_donations(fundraiser.id, page)
            donations.extend(result.donations)
            page += 1
            if page >= result.total_pages or not result.donations:
                break
        return donations

    async def _collect_new(self, fundraiser_id: str) -> list[Donation]:
        """Unseen donations, newest first, stopping at the first page with a known donation."""
        collected: list[Donation] = []
        keys: set[str] = set()
        for page in range(MAX_PAGES):
            result = await self.client.get_donations(fundraiser_id, page)
            seen = self.db.seen_keys([d.key for d in result.donations])
            for d in result.donations:
                # Pages can shift while we read them, so also dedupe within this run.
                if d.key not in seen and d.key not in keys:
                    collected.append(d)
                    keys.add(d.key)
            if seen or page + 1 >= result.total_pages or not result.donations:
                break
        else:
            log.warning("Stopped after %d pages without reaching known donations", MAX_PAGES)
        return collected
