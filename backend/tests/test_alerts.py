import asyncio

import httpx
import pytest

from mh_alert.alerts import AlertManager, format_kr, pick_tier, render
from mh_alert.db import Database
from mh_alert.hub import OverlayHub
from mh_alert.media import MediaLibrary
from mh_alert.mh_client import Donation, MHClient, MHError, parse_slug
from mh_alert.models import SECRET_MASK, Settings, Tier


@pytest.mark.parametrize("value", [
    "https://bossan.musikhjalpen.se/min-bossa-2026/",
    "https://bossan.musikhjalpen.se/min-bossa-2026?utm=x",
    "bossan.musikhjalpen.se/min-bossa-2026",
    "min-bossa-2026",
])
def test_parse_slug(value):
    assert parse_slug(value) == "min-bossa-2026"


@pytest.mark.parametrize("value", ["", "https://bossan.musikhjalpen.se/", "../etc/passwd"])
def test_parse_slug_rejects_garbage(value):
    with pytest.raises(MHError):
        parse_slug(value)


async def test_client_parses_donations_with_hidden_amount():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/donations/abc/0")
        return httpx.Response(200, json={
            "donations": [{"amount": None, "name": " Anna ", "paidUtc": "2026-12-01T10:00:00Z"},
                          {"amount": 50.0, "name": "", "paidUtc": "2026-12-01T09:00:00Z"}],
            "pageNumber": 0, "totalPageCount": 2,
        })

    client = MHClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    page = await client.get_donations("abc", 0)
    assert [(d.name, d.amount) for d in page.donations] == [("Anna", None), (None, 50)]
    assert page.total_pages == 2
    assert page.donations[0].key != page.donations[1].key


async def test_identical_donations_on_a_page_get_distinct_keys():
    same = {"amount": 100, "name": None, "paidUtc": "2026-12-01T10:00:00Z"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"donations": [same, same], "pageNumber": 0, "totalPageCount": 1})

    client = MHClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    first, second = (await client.get_donations("abc", 0)).donations
    assert first.key != second.key
    # The first occurrence keeps the pre-existing key so stored donations still match.
    assert first.key == Donation(None, 100, "2026-12-01T10:00:00Z").key


async def test_client_conditional_entry_request():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == 'W/"1"':
            return httpx.Response(304)
        return httpx.Response(200, json={"amount": 850, "donationCount": 15, "goal": 0}, headers={"etag": 'W/"1"'})

    client = MHClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    entry, etag = await client.get_entry("abc")
    assert (entry.amount, entry.donation_count, etag) == (850, 15, 'W/"1"')
    assert await client.get_entry("abc", etag) == (None, etag)


def test_render_and_format():
    assert format_kr(1234567) == "1 234 567"
    assert format_kr(None) == "?"
    assert render("{name} gav {amount} kr {unknown}", {"name": "Bo", "amount": "50"}) == "Bo gav 50 kr {unknown}"
    assert render("{name.__class__}", {"name": "x"}) == "{name.__class__}"


def test_pick_tier():
    small, big = Tier(name="small", min_amount=0), Tier(name="big", min_amount=200)
    assert pick_tier([big, small], 199).name == "small"
    assert pick_tier([big, small], 200).name == "big"
    assert pick_tier([big, small], None).name == "small"
    assert pick_tier([], 10).name == "Donation"


def test_settings_secret_masking():
    stored = Settings()
    stored.twitch.token = "oauth:secret"
    masked = stored.masked()
    assert masked.twitch.token == SECRET_MASK and masked.hue.app_key == ""
    incoming = Settings.model_validate(masked.model_dump())
    assert incoming.merge_secrets_from(stored).twitch.token == "oauth:secret"


class RecordingSink:
    name = "rec"

    def __init__(self):
        self.alerts = []
        self.skips = 0

    async def on_alert(self, alert, settings):
        self.alerts.append(alert)

    async def on_skip(self):
        self.skips += 1


@pytest.fixture
def manager(tmp_path):
    db = Database(tmp_path / "t.db")
    media = MediaLibrary(tmp_path / "media")
    (media.dir("gifs") / "a.gif").write_bytes(b"GIF89a")
    (media.dir("gifs") / "b.gif").write_bytes(b"GIF89a")
    settings = Settings(cooldown_seconds=0, tiers=[
        Tier(name="small", min_amount=0, gifs=["a.gif", "b.gif", "missing.gif"], duration_seconds=1,
             text="{name}: {amount} kr", text_hidden_amount="{name} gav något", twitch_message="{name} {total}"),
    ])
    sink = RecordingSink()
    mgr = AlertManager(db, media, OverlayHub(), lambda: settings, sinks=[sink])
    yield mgr, sink, settings
    db.close()


def test_build_resolves_text_and_cycles_gifs(manager):
    mgr, _, settings = manager
    first = mgr.build(mgr.db.get_alert(mgr.enqueue("Bo", 1500, 9000)), settings)
    hidden = mgr.build(mgr.db.get_alert(mgr.enqueue(None, None, 9000)), settings)
    assert first.text == "Bo: 1 500 kr"
    assert first.chat_text == "Bo 9 000"
    assert hidden.text == "En hjälte gav något"
    assert [first.gif_url, hidden.gif_url] == ["/media/gifs/a.gif", "/media/gifs/b.gif"]


def test_overlay_payload_includes_existing_sound_and_volume(manager):
    mgr, _, settings = manager
    settings.tiers[0].sound = "ding dong.mp3"
    settings.tiers[0].volume = 0.35
    (mgr.media.dir("sounds") / settings.tiers[0].sound).write_bytes(b"sound")
    alert = mgr.build(mgr.db.get_alert(mgr.enqueue("Bo", 10, None)), settings)
    payload = alert.overlay_payload(settings)
    assert payload["sound_url"] == "/media/sounds/ding%20dong.mp3"
    assert payload["volume"] == 0.35
    assert alert.overlay_payload(settings, remaining_ms=1000)["sound_url"] is None
    settings.tiers[0].sound = "missing.mp3"
    assert mgr.build(mgr.db.get_alert(alert.id), settings).sound_url is None


async def test_dispatcher_plays_in_order_and_skips(manager):
    mgr, sink, settings = manager
    for i in range(3):
        mgr.enqueue(f"D{i}", 10, None)
    settings.tiers[0].duration_seconds = 5  # long enough that we have to skip
    task = asyncio.create_task(mgr.run())
    for _ in range(3):
        for _ in range(100):
            if mgr.current is not None:
                break
            await asyncio.sleep(0.01)
        assert mgr.skip()
        await asyncio.sleep(0.05)
    task.cancel()
    assert [a.name for a in sink.alerts] == ["D0", "D1", "D2"]
    assert sink.skips == 3
    assert [a.status for a in mgr.db.alerts(("done", "skipped"), limit=10)] == ["skipped"] * 3


async def test_paused_queue_does_not_play(manager):
    mgr, sink, settings = manager
    settings.alerts_paused = True
    mgr.enqueue("D", 10, None)
    task = asyncio.create_task(mgr.run())
    await asyncio.sleep(0.1)
    task.cancel()
    assert sink.alerts == []
    assert len(mgr.db.alerts(("queued",))) == 1


def test_playing_alert_is_requeued_after_restart(tmp_path):
    db = Database(tmp_path / "r.db")
    alert_id = db.enqueue_alert("X", 1, None)
    db.set_alert_status(alert_id, "playing")
    db.close()
    reopened = Database(tmp_path / "r.db")
    assert reopened.next_queued_alert().id == alert_id
    reopened.close()


async def test_broken_alert_is_skipped_instead_of_blocking_the_queue(manager, monkeypatch):
    mgr, sink, _ = manager
    broken = mgr.enqueue("Broken", 10, None)
    mgr.enqueue("Fine", 10, None)
    original = mgr.build
    monkeypatch.setattr(mgr, "build", lambda row, s: original(row, s) if row.id != broken else 1 / 0)
    task = asyncio.create_task(mgr.run())
    for _ in range(100):
        if sink.alerts:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    assert [a.name for a in sink.alerts] == ["Fine"]
    assert mgr.db.get_alert(broken).status == "skipped"


async def test_pausing_interrupts_cooldown(manager):
    mgr, _, settings = manager
    settings.cooldown_seconds = 60
    cooldown = asyncio.create_task(mgr._cooldown(settings.cooldown_seconds))
    await asyncio.sleep(0.05)
    settings.alerts_paused = True
    await asyncio.wait_for(cooldown, timeout=1)


def test_invalid_stored_settings_fall_back_to_defaults(tmp_path):
    db = Database(tmp_path / "s.db")
    db._conn.execute("INSERT OR REPLACE INTO settings (id, json) VALUES (1, ?)", ('{"tiers": "not a list"}',))
    assert db.load_settings().model_dump(exclude={"tiers"}) == Settings().model_dump(exclude={"tiers"})
    backups = list(tmp_path.glob("settings-invalid-*.json"))
    assert [b.read_text() for b in backups] == ['{"tiers": "not a list"}']
    db.close()
