"""Refresh interval."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer
from .settings import MAX_REFRESH_MINUTES, MIN_REFRESH_MINUTES


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([RefreshInterval(entry.runtime_data)])


class RefreshInterval(TrmnlEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = MIN_REFRESH_MINUTES
    _attr_native_max_value = MAX_REFRESH_MINUTES
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "refresh_interval")

    @property
    def native_value(self) -> int:
        return self.server.store.settings.refresh_minutes

    async def async_set_native_value(self, value: float) -> None:
        await self.server.async_change_settings(refresh_minutes=round(value))
