"""Pairing."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([PairButton(entry.runtime_data), UnpairButton(entry.runtime_data)])


class PairButton(TrmnlEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "pair")

    async def async_press(self) -> None:
        self.server.open_pairing()


class UnpairButton(TrmnlEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "unpair")

    async def async_press(self) -> None:
        await self.server.async_unpair()
