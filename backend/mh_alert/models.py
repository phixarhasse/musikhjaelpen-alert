import uuid

from pydantic import BaseModel, Field, field_validator

SECRET_MASK = "••••••••"


def _id() -> str:
    return uuid.uuid4().hex[:8]


class Tier(BaseModel):
    """An alert style used for donations of at least `min_amount` kr."""

    id: str = Field(default_factory=_id)
    name: str = "Donation"
    min_amount: int = 0
    gifs: list[str] = Field(default_factory=list)
    gif_order: str = "cycle"  # "cycle" | "random"
    sound: str | None = None
    volume: float = 1.0
    text: str = "{name} skänkte {amount} kr!"
    text_hidden_amount: str = "{name} skänkte en gåva!"
    duration_seconds: float = 10.0
    hue_effect: str = "flash_green"  # "none" | "flash_green" | "rainbow"
    twitch_message: str = "💚 {name} skänkte {amount} kr till bössan! Totalt: {total} kr"

    @field_validator("volume")
    @classmethod
    def _clamp_volume(cls, v: float) -> float:
        return min(max(v, 0.0), 1.0)

    @field_validator("duration_seconds")
    @classmethod
    def _min_duration(cls, v: float) -> float:
        return min(max(v, 1.0), 120.0)


class TwitchSettings(BaseModel):
    enabled: bool = False
    channel: str = ""
    nick: str = ""
    token: str = ""


class HueSettings(BaseModel):
    enabled: bool = False
    bridge_ip: str = ""
    app_key: str = ""
    restore_effect: str = "prism"  # effect to leave the lights in after an alert ("no_effect" to skip)


class OverlaySettings(BaseModel):
    text_color: str = "#F46607"
    font_size_px: int = 48
    font_family: str = "sans-serif"


class Settings(BaseModel):
    moneybox: str = ""  # URL or slug, e.g. https://bossan.musikhjalpen.se/min-bossa
    poll_interval_seconds: float = 4.0
    cooldown_seconds: float = 2.0
    alerts_paused: bool = False
    anonymous_name: str = "En hjälte"
    tiers: list[Tier] = Field(
        default_factory=lambda: [
            Tier(name="Donation", min_amount=0, gifs=["salute.gif"]),
            Tier(
                name="Stor donation",
                min_amount=200,
                gifs=["g1.gif", "g2.gif", "g3.gif"],
                text="🎉 STOR donation! {name} skänkte {amount} kr! 🎉",
                hue_effect="rainbow",
                twitch_message="🎉 STOR donation! {name} skänkte {amount} kr! Totalt: {total} kr",
            ),
        ]
    )
    overlay: OverlaySettings = Field(default_factory=OverlaySettings)
    twitch: TwitchSettings = Field(default_factory=TwitchSettings)
    hue: HueSettings = Field(default_factory=HueSettings)

    @field_validator("poll_interval_seconds")
    @classmethod
    def _min_poll(cls, v: float) -> float:
        # Be polite to Musikhjälpen's servers.
        return min(max(v, 2.0), 300.0)

    @field_validator("cooldown_seconds")
    @classmethod
    def _min_cooldown(cls, v: float) -> float:
        return min(max(v, 0.0), 600.0)

    def masked(self) -> "Settings":
        copy = self.model_copy(deep=True)
        if copy.twitch.token:
            copy.twitch.token = SECRET_MASK
        if copy.hue.app_key:
            copy.hue.app_key = SECRET_MASK
        return copy

    def merge_secrets_from(self, previous: "Settings") -> "Settings":
        """Keep stored secrets when the admin page sends back the masked placeholder."""
        if self.twitch.token == SECRET_MASK:
            self.twitch.token = previous.twitch.token
        if self.hue.app_key == SECRET_MASK:
            self.hue.app_key = previous.hue.app_key
        return self
