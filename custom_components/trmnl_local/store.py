"""What survives a restart: the paired device, the settings, the last check-in and readings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .readings import Readings
from .settings import Settings


@dataclass(frozen=True)
class Device:
    mac: str
    token: str = field(repr=False)
    friendly_id: str
    width: int = 800
    height: int = 480


@dataclass(frozen=True)
class CheckIn:
    at: datetime
    next: datetime
    battery: float | None
    signal: int | None
    firmware: str | None


class TrmnlStore:
    """One file per device, readable by Home Assistant only."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry_id}", private=True)
        self.is_new = True
        self.device: Device | None = None
        self.settings = Settings()
        self.check_in: CheckIn | None = None
        self.readings = Readings()

    async def async_load(self) -> None:
        if (data := await self._store.async_load()) is None:
            return
        self.is_new = False
        self.settings = Settings.from_dict(data["settings"])
        self.readings = Readings(data.get("readings"))
        if device := data["device"]:
            self.device = Device(**device)
        if check_in := data["check_in"]:
            self.check_in = CheckIn(
                at=datetime.fromisoformat(check_in["at"]),
                next=datetime.fromisoformat(check_in["next"]),
                battery=check_in["battery"],
                signal=check_in["signal"],
                firmware=check_in["firmware"],
            )

    async def async_save(self) -> None:
        device, check_in = self.device, self.check_in
        await self._store.async_save(
            {
                "settings": self.settings.as_dict(),
                "readings": self.readings.as_dict(),
                "device": device
                and {
                    "mac": device.mac,
                    "token": device.token,
                    "friendly_id": device.friendly_id,
                    "width": device.width,
                    "height": device.height,
                },
                "check_in": check_in
                and {
                    "at": check_in.at.isoformat(),
                    "next": check_in.next.isoformat(),
                    "battery": check_in.battery,
                    "signal": check_in.signal,
                    "firmware": check_in.firmware,
                },
            }
        )

    async def async_remove(self) -> None:
        await self._store.async_remove()
