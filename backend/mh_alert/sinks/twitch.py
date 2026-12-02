"""Posts a chat message to Twitch when an alert plays (IRC over TLS, auto-reconnect)."""

import asyncio
import logging
import ssl
import time
from typing import Callable

from ..models import Settings, TwitchSettings
from .base import Alert

log = logging.getLogger("twitch")

HOST = "irc.chat.twitch.tv"
PORT = 6697
SEND_INTERVAL = 1.6  # stay well below Twitch's 20 messages / 30 s limit
MAX_MESSAGE_AGE = 300.0


def sanitize(text: str) -> str:
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())[:450]


class TwitchSink:
    name = "twitch"

    def __init__(self, get_settings: Callable[[], Settings]):
        self.get_settings = get_settings
        self._config: TwitchSettings | None = None
        self._task: asyncio.Task | None = None
        self._outbox: asyncio.Queue[tuple[float, str]] = asyncio.Queue(maxsize=100)
        self._pending: tuple[float, str] | None = None  # taken from the outbox but not yet sent
        self._joined = asyncio.Event()
        self._connected = False
        self._message = "Avstängd"

    async def start(self) -> None:
        self.reconfigure(self.get_settings())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self._set_connected(False)

    def _set_connected(self, connected: bool) -> None:
        self._connected = connected
        if connected:
            self._joined.set()
        else:
            self._joined.clear()

    def _discard_outbox(self) -> None:
        self._pending = None
        while not self._outbox.empty():
            self._outbox.get_nowait()

    def reconfigure(self, settings: Settings) -> None:
        config = settings.twitch.model_copy()
        if config == self._config and (self._task is not None or not config.enabled):
            return
        if self._config and config.channel.lower().lstrip("#") != self._config.channel.lower().lstrip("#"):
            self._discard_outbox()  # don't post messages meant for the old channel
        self._config = config
        if self._task:
            self._task.cancel()
            self._task = None
        self._set_connected(False)
        if not config.enabled:
            self._message = "Avstängd"
            return
        if not (config.channel and config.nick and config.token):
            self._message = "Kanal, användarnamn och token krävs"
            return
        self._task = asyncio.create_task(self._run(config))

    def send(self, text: str) -> bool:
        text = sanitize(text)
        if not text or self._task is None:
            return False
        try:
            self._outbox.put_nowait((time.time(), text))
            return True
        except asyncio.QueueFull:
            log.warning("Twitch outbox full; dropping message")
            return False

    async def on_alert(self, alert: Alert, settings: Settings) -> None:
        if settings.twitch.enabled and alert.chat_text:
            self.send(alert.chat_text)

    async def on_skip(self) -> None:
        pass

    def status(self) -> dict:
        enabled = bool(self._config and self._config.enabled)
        return {"enabled": enabled, "ok": self._connected, "message": self._message}

    async def _run(self, config: TwitchSettings) -> None:
        backoff = 2.0
        channel = config.channel.lower().lstrip("#")
        token = config.token if config.token.startswith("oauth:") else f"oauth:{config.token}"
        while True:
            writer = None
            joined = False
            try:
                self._message = "Ansluter…"
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(HOST, PORT, ssl=ssl.create_default_context(), server_hostname=HOST),
                    timeout=15,
                )
                writer.write(f"PASS {token}\r\nNICK {config.nick.lower()}\r\nJOIN #{channel}\r\n".encode())
                await writer.drain()
                await self._session(reader, writer, channel)
            except asyncio.CancelledError:
                if writer:
                    writer.close()
                raise
            except Exception as exc:
                self._message = f"Frånkopplad: {exc or exc.__class__.__name__}"
                log.warning("Twitch connection problem: %s", self._message)
            finally:
                joined = self._connected
                self._set_connected(False)
                if writer:
                    writer.close()
            if joined:
                backoff = 2.0
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, channel: str) -> None:
        sender = asyncio.create_task(self._sender(writer, channel))
        try:
            while True:
                raw = await asyncio.wait_for(reader.readline(), timeout=360)  # Twitch PINGs every ~5 min
                if not raw:
                    raise ConnectionError("servern stängde anslutningen")
                line = raw.decode(errors="ignore").rstrip()
                if line.startswith("PING"):
                    writer.write(f"PONG {line[5:]}\r\n".encode())
                    await writer.drain()
                elif "Login authentication failed" in line or "Improperly formatted auth" in line:
                    raise ConnectionError("inloggningen misslyckades – kontrollera token")
                elif f" JOIN #{channel}" in line and not self._connected:
                    self._set_connected(True)
                    self._message = f"Ansluten till #{channel}"
                    log.info("Connected to Twitch chat #%s", channel)
                elif " NOTICE " in line:
                    log.info("Twitch: %s", line.split(" :", 1)[-1])
        finally:
            sender.cancel()

    async def _sender(self, writer: asyncio.StreamWriter, channel: str) -> None:
        try:
            while True:
                await self._joined.wait()
                if self._pending is None:
                    self._pending = await self._outbox.get()
                queued_at, text = self._pending
                if time.time() - queued_at > MAX_MESSAGE_AGE:
                    log.info("Dropping stale Twitch message: %s", text)
                    self._pending = None
                    continue
                writer.write(f"PRIVMSG #{channel} :{text}\r\n".encode())
                await writer.drain()
                self._pending = None
                log.info("Twitch -> %s", text)
                await asyncio.sleep(SEND_INTERVAL)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Closing the connection makes the reader loop fail, which triggers a reconnect;
            # the unsent message stays in _pending and is retried afterwards.
            log.warning("Twitch send failed: %s", exc)
            writer.close()
