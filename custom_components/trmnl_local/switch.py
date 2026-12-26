"""Sleep at night."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([SleepSwitch(entry.runtime_data)])


class SleepSwitch(TrmnlEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "sleep")

    @property
    def is_on(self) -> bool:
        return self.server.store.settings.sleep

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.server.async_change_settings(sleep=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.server.async_change_settings(sleep=False)
