import sqlite3
import socket
import sys
import tempfile
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fakes import FakeMH, donation
from mh_alert import app as app_module, media
from mh_alert.app import create_app
from mh_alert.__main__ import _port_free
from mh_alert.models import SECRET_MASK
from mh_alert.mh_client import MHError


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX socket reuse semantics")
def test_port_check_allows_restart_but_rejects_active_listener():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert not _port_free("127.0.0.1", port)
        with socket.create_connection(("127.0.0.1", port)) as client:
            connection, _ = listener.accept()
            connection.close()
            assert client.recv(1) == b""
    assert _port_free("127.0.0.1", port)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url="http://localhost") as c:
        yield c


def test_settings_roundtrip_keeps_masked_secrets(client):
    settings = client.get("/api/settings").json()
    settings["twitch"]["token"] = "oauth:abc"
    settings["moneybox"] = "min-bossa"
    assert client.put("/api/settings", json=settings).json()["twitch"]["token"] == SECRET_MASK

    again = client.get("/api/settings").json()
    again["poll_interval_seconds"] = 0.1  # clamped to a polite minimum
    saved = client.put("/api/settings", json=again).json()
    assert saved["poll_interval_seconds"] == 2.0
    assert client.app.state.services.settings.twitch.token == "oauth:abc"


def test_cross_origin_writes_are_blocked(client):
    response = client.post("/api/alerts/test", json={}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert client.post("/api/alerts/test", json={}, headers={"Origin": "http://localhost"}).status_code == 200


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost:1234", "https://localhost"])
def test_overlay_rejects_cross_origin_websockets(client, origin):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("ws://localhost/ws/overlay", headers={"Origin": origin}):
            pass
    assert exc.value.code == 1008
    assert client.get("/healthz").json()["overlays"] == 0


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("ws://localhost/ws/overlay", "http://localhost"),
        ("ws://127.0.0.1:8080/ws/overlay", "http://127.0.0.1:8080"),
        ("ws://localhost:5173/ws/overlay", "http://localhost:5173"),
        ("wss://localhost/ws/overlay", "https://localhost"),
    ],
)
def test_overlay_accepts_same_origin_websockets(client, url, origin):
    with client.websocket_connect(url, headers={"Origin": origin}):
        assert client.get("/healthz").json()["overlays"] == 1


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "localhost.evil.example"])
def test_requests_for_foreign_hosts_are_rejected(client, host):
    # DNS rebinding: the attacker's page is same-origin with its own hostname.
    headers = {"Host": host, "Origin": f"http://{host}"}
    assert client.get("/api/settings", headers=headers).status_code == 400
    assert client.post("/api/alerts/clear", headers=headers).status_code == 400
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/overlay", headers={"Host": host}):
            pass


@pytest.mark.parametrize("host", ["localhost:8080", "127.0.0.1:8080", "[::1]:8080", "192.168.1.10:8080"])
def test_local_and_ip_hosts_are_allowed(client, host):
    assert client.get("/healthz", headers={"Host": host}).status_code == 200


def test_extra_allowed_host(tmp_path):
    app = create_app(tmp_path, start_workers=False, allowed_hosts=["MyPC.local"])
    with TestClient(app, base_url="http://mypc.local:8080") as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/healthz", headers={"Host": "other.local"}).status_code == 400


def test_oversized_upload_is_rejected_without_leftovers(client, monkeypatch):
    monkeypatch.setattr(media, "MAX_UPLOAD_BYTES", 10)
    response = client.post("/api/media/sounds", files={"file": ("big.mp3", b"x" * 11)})
    assert response.status_code == 413
    assert sorted(p.name for p in client.app.state.services.media.dir("sounds").iterdir()) == []


def test_chunked_upload_respects_exact_limit(client, monkeypatch):
    prefix = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="test.mp3"\r\n\r\n'
    suffix = b"\r\n--boundary--\r\n"
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(app_module, "_MULTIPART_OVERHEAD", len(prefix) + len(suffix))
    monkeypatch.setattr(media, "MAX_UPLOAD_BYTES", 10)
    headers = {"Content-Type": "multipart/form-data; boundary=boundary", "Transfer-Encoding": "chunked"}

    def upload(data):
        return client.post("/api/media/sounds", content=iter([prefix, data, suffix]), headers=headers)

    assert upload(b"x" * 10).status_code == 200
    assert upload(b"x" * 11).status_code == 413
    assert (client.app.state.services.media.dir("sounds") / "test.mp3").read_bytes() == b"x" * 10


@pytest.mark.parametrize("content_length", [None, "1"])
async def test_stream_limit_stops_reading_and_closes_multipart_temporary_file(tmp_path, monkeypatch, content_length):
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(app_module, "_MULTIPART_OVERHEAD", 512)
    files = []

    def tracked_tempfile(*args, **kwargs):
        kwargs["max_size"] = 64
        file = tempfile.SpooledTemporaryFile(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", tracked_tempfile)
    app = create_app(tmp_path, start_workers=False)
    prefix = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="test.mp3"\r\n\r\n'
    messages = [
        {"type": "http.request", "body": prefix + b"x" * 1024, "more_body": True},
        {"type": "http.request", "body": b"x" * 600, "more_body": True},
        {"type": "http.request", "body": b"unread", "more_body": False},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/media/sounds",
        "raw_path": b"/api/media/sounds", "query_string": b"", "root_path": "",
        "headers": [(b"host", b"localhost"), (b"content-type", b"multipart/form-data; boundary=boundary")],
        "server": ("localhost", 80), "client": ("127.0.0.1", 1234),
    }
    if content_length is not None:
        scope["headers"].append((b"content-length", content_length.encode()))
    try:
        await app(scope, receive, send)
    finally:
        await app.state.services.stop()

    assert sent[0]["status"] == 413
    assert media.MediaTooLarge.MESSAGE.encode() in b"".join(m.get("body", b"") for m in sent)
    assert len(messages) == 1
    assert len(files) == 1 and files[0]._rolled and files[0].closed
    assert list((tmp_path / "media" / "sounds").iterdir()) == []


def test_hue_pair_rejects_non_local_addresses(client):
    for ip in ("8.8.8.8", "127.0.0.1", "example.com"):
        assert client.post("/api/hue/pair", json={"bridge_ip": ip}).status_code == 400


def test_media_upload_validation_and_serving(client):
    assert any(m["name"] == "salute.gif" for m in client.get("/api/media").json()["gifs"])

    bad = client.post("/api/media/sounds", files={"file": ("evil.exe", b"MZ")})
    assert bad.status_code == 400
    ok = client.post("/api/media/sounds", files={"file": ("../ding dong.mp3", b"ID3")})
    assert ok.json()["name"] == "ding dong.mp3"
    assert client.get("/media/sounds/ding dong.mp3").content == b"ID3"
    assert client.get("/media/sounds/..%2Fmh-alert.db").status_code == 404
    assert client.delete("/api/media/sounds/ding dong.mp3").status_code == 200


def test_overlay_fonts_default_upload_and_persist(client):
    settings = client.get("/api/settings").json()
    assert settings["overlay"]["font_family"] == "sans-serif"
    assert client.post("/api/media/fonts", files={"file": ("bad.exe", b"MZ")}).status_code == 400
    upload = client.post("/api/media/fonts", files={"file": ("my font.woff2", b"font")})
    assert upload.status_code == 200
    assert client.get("/api/media").json()["fonts"] == [upload.json()]
    assert client.get("/media/fonts/my%20font.woff2").content == b"font"
    settings["overlay"]["font_family"] = "uploaded:my font.woff2"
    assert client.put("/api/settings", json=settings).status_code == 200
    assert client.get("/api/settings").json()["overlay"]["font_family"] == "uploaded:my font.woff2"


def test_test_alert_is_queued_and_overlay_connects(client):
    alert_id = client.post("/api/alerts/test", json={"name": "Bo", "amount": 300}).json()["id"]
    status = client.get("/api/status").json()
    assert [a["id"] for a in status["queue"]] == [alert_id]
    with client.websocket_connect("ws://localhost/ws/overlay"):
        assert client.get("/healthz").json()["overlays"] == 1


def test_new_donation_reaches_overlay_end_to_end(tmp_path):
    mh = FakeMH([donation(1)])
    app = create_app(tmp_path, mh_client=mh)
    services = app.state.services
    services.settings.moneybox = "testbox"
    services.settings.cooldown_seconds = 0
    services.settings.tiers[-1].sound = "ding.mp3"
    services.settings.tiers[-1].volume = 0.4
    (services.media.dir("sounds") / "ding.mp3").write_bytes(b"sound")
    with TestClient(app, base_url="http://localhost") as c, c.websocket_connect("ws://localhost/ws/overlay") as overlay:
        for _ in range(100):  # wait for the baseline poll
            if services.poller.status.state == "ok":
                break
            time.sleep(0.02)
        mh.add(donation(2, amount=500, name="Stina"))
        services.poller.wake()
        message = overlay.receive_json()
        assert message["type"] == "alert"
        assert message["alert"]["text"] == "🎉 STOR donation! Stina skänkte 500 kr! 🎉"
        assert message["alert"]["gif_url"].startswith("/media/gifs/")
        assert message["alert"]["sound_url"] == "/media/sounds/ding.mp3"
        assert message["alert"]["volume"] == 0.4
        services.alerts.skip()
        assert overlay.receive_json() == {"type": "hide", "id": message["alert"]["id"], "skipped": True}


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("failure_point", ["BEFORE INSERT ON alerts", "BEFORE UPDATE ON kv"])
async def test_failed_poll_commit_preserves_donations_and_alerts_for_retry(tmp_path, fallback, failure_point):
    mh = FakeMH([donation(1)])
    app = create_app(tmp_path, mh_client=mh, start_workers=False)
    services = app.state.services
    services.settings.moneybox = "testbox"
    try:
        await services.poller.tick()
        baseline = services.db.kv_get("poller:testbox")
        mh.add(donation(2, amount=100), donation(3, amount=200))
        if fallback:
            mh.fail_donations = True
            for _ in range(2):
                with pytest.raises(MHError):
                    await services.poller.tick()
            baseline = services.db.kv_get("poller:testbox")

        with sqlite3.connect(tmp_path / "mh-alert.db") as connection:
            connection.execute(f"""
                CREATE TRIGGER fail_progress {failure_point}
                BEGIN SELECT RAISE(ABORT, 'simulated disk failure'); END
            """)
        with pytest.raises(sqlite3.IntegrityError, match="simulated disk failure"):
            await services.poller.tick()

        assert services.db.alerts(("queued",)) == []
        assert services.db.seen_keys([donation(2, 100).key, donation(3, 200).key]) == set()
        assert services.db.kv_get("poller:testbox") == baseline
        with sqlite3.connect(tmp_path / "mh-alert.db") as connection:
            connection.execute("DROP TRIGGER fail_progress")
    finally:
        await services.stop()

    restarted = create_app(tmp_path, mh_client=mh, start_workers=False).state.services
    restarted.settings.moneybox = "testbox"
    try:
        await restarted.poller.tick()
        queued = restarted.db.alerts(("queued",))
        assert [a.amount for a in queued] == ([300] if fallback else [100, 200])
        await restarted.poller.tick()
        assert restarted.db.alerts(("queued",)) == queued
    finally:
        await restarted.stop()
