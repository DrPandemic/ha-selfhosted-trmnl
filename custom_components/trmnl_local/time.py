"""Sleep hours."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    server = entry.runtime_data
    async_add_entities(
        [
            SleepTime(server, "sleep_from"),
            SleepTime(server, "sleep_until"),
        ]
    )


class SleepTime(TrmnlEntity, TimeEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer, key: str) -> None:
        super().__init__(server, key)
        self._key = key

    @property
    def native_value(self) -> time:
        return getattr(self.server.store.settings, self._key)

    async def async_set_value(self, value: time) -> None:
        await self.server.async_change_settings(**{self._key: value})
