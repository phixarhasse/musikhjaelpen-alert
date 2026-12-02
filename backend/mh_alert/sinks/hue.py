"""Philips Hue light effects on alerts (CLIP v2 + v1 group alert), fully async and non-blocking."""

import asyncio
import ipaddress
import logging
from typing import Callable

import httpx

from ..models import HueSettings, Settings
from .base import Alert

log = logging.getLogger("hue")

EFFECTS = ("none", "flash_green", "rainbow")
GREEN_XY = {"x": 0.1673, "y": 0.5968}
FLASH_SECONDS = 8.0


class HueError(Exception):
    pass


def validate_bridge_ip(value: str) -> str:
    """Hue bridges live on the local network; refuse anything else before sending requests to it."""
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        raise HueError("Ange bryggans IP-adress, t.ex. 192.168.1.20") from None
    if address.is_loopback or not (address.is_private or address.is_link_local):
        raise HueError("Bryggan måste ha en lokal IP-adress (t.ex. 192.168.x.x)")
    return str(address)


async def discover_bridges() -> list[str]:
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get("https://discovery.meethue.com/")
        response.raise_for_status()
        return [b["internalipaddress"] for b in response.json() if b.get("internalipaddress")]


async def pair(bridge_ip: str) -> str:
    """Requires the link button on the bridge to have been pressed within the last 30 s."""
    async with httpx.AsyncClient(timeout=8, verify=False) as client:
        response = await client.post(f"https://{bridge_ip}/api", json={"devicetype": "mh_alert#app", "generateclientkey": True})
        response.raise_for_status()
        result = response.json()[0]
    if "success" in result:
        return result["success"]["username"]
    error = result.get("error", {})
    if error.get("type") == 101:
        raise HueError("Tryck på knappen på Hue-bryggan och försök igen inom 30 sekunder")
    raise HueError(error.get("description") or "Okänt fel vid parkoppling")


class HueSink:
    name = "hue"

    def __init__(self, get_settings: Callable[[], Settings]):
        self.get_settings = get_settings
        self._config: HueSettings | None = None
        self._lights: list[str] = []
        self._effect_lock = asyncio.Lock()
        self._ok = False
        self._message = "Avstängd"

    async def start(self) -> None:
        self.reconfigure(self.get_settings())

    async def stop(self) -> None:
        pass

    def reconfigure(self, settings: Settings) -> None:
        config = settings.hue.model_copy()
        if config != self._config:
            self._config = config
            self._lights = []
            self._ok = False
            if not config.enabled:
                self._message = "Avstängd"
            elif not (config.bridge_ip and config.app_key):
                self._message = "Brygga och app-nyckel krävs (parkoppla)"
            else:
                self._message = "Inte testad än"

    def status(self) -> dict:
        enabled = bool(self._config and self._config.enabled)
        return {"enabled": enabled, "ok": self._ok, "message": self._message}

    def _client(self, config: HueSettings) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=5, verify=False,  # the bridge uses a self-signed certificate
            headers={"hue-application-key": config.app_key},
        )

    async def _ensure_lights(self, client: httpx.AsyncClient, config: HueSettings) -> list[str]:
        if not self._lights:
            response = await client.get(f"https://{config.bridge_ip}/clip/v2/resource/light")
            if response.status_code in (401, 403):
                raise HueError("App-nyckeln nekades av bryggan – parkoppla igen")
            response.raise_for_status()
            self._lights = [item["id"] for item in response.json().get("data", []) if item.get("id")]
            log.info("Hue: found %d lights", len(self._lights))
        return self._lights

    async def _set_all(self, client: httpx.AsyncClient, config: HueSettings, state: dict) -> None:
        lights = await self._ensure_lights(client, config)
        results = await asyncio.gather(
            *(client.put(f"https://{config.bridge_ip}/clip/v2/resource/light/{lid}", json=state) for lid in lights),
            return_exceptions=True,
        )
        failures = [r for r in results if isinstance(r, Exception) or not r.is_success]
        if failures:
            log.debug("Hue: %d/%d lights failed to update", len(failures), len(lights))

    async def _group_alert(self, client: httpx.AsyncClient, config: HueSettings, alert: str) -> None:
        await client.put(f"https://{config.bridge_ip}/api/{config.app_key}/groups/0/action", json={"alert": alert})

    async def _restore(self, client: httpx.AsyncClient, config: HueSettings) -> None:
        if config.restore_effect and config.restore_effect != "no_effect":
            await self._set_all(client, config, {"effects_v2": {"action": {"effect": config.restore_effect}}})

    async def run_effect(self, effect: str) -> None:
        config = self._config
        if not config or not config.enabled or effect not in EFFECTS or effect == "none":
            return
        if not (config.bridge_ip and config.app_key):
            return
        if self._effect_lock.locked():
            log.debug("Hue effect already running; skipping %s", effect)
            return
        async with self._effect_lock, self._client(config) as client:
            try:
                if effect == "flash_green":
                    await self._set_all(client, config, {"on": {"on": True}, "dimming": {"brightness": 80}, "color": {"xy": GREEN_XY}})
                elif effect == "rainbow":
                    await self._set_all(client, config, {"on": {"on": True}, "effects_v2": {"action": {"effect": "prism"}}})
                await asyncio.sleep(0.3)
                await self._group_alert(client, config, "lselect")
                self._ok, self._message = True, "OK"
                await asyncio.sleep(FLASH_SECONDS)
            except (httpx.HTTPError, HueError) as exc:
                self._ok, self._message = False, f"Fel: {exc}"
                log.warning("Hue effect failed: %s", exc)
                self._lights = []
            finally:
                try:
                    await self._group_alert(client, config, "none")
                    await self._restore(client, config)
                except httpx.HTTPError:
                    pass

    async def on_alert(self, alert: Alert, settings: Settings) -> None:
        if settings.hue.enabled:
            await self.run_effect(alert.tier.hue_effect)

    async def on_skip(self) -> None:
        pass
