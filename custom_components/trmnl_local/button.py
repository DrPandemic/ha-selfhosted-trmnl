"""Pairing."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([PairButton(entry.runtime_data), UnpairButton(entry.runtime_data)])


class PairButton(TrmnlEntity, ButtonEntity):
    """Its name says how the pairing is going, because a button has no state to show."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "pair")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._show_progress()  # Not earlier: the entity's id comes from its first name.

    @callback
    def _handle_update(self) -> None:
        self._show_progress()
        super()._handle_update()

    @callback
    def _show_progress(self) -> None:
        if self.server.is_pairing:
            name, self._attr_icon = "pair_waiting", "mdi:timer-sand"
        elif self.server.store.device:
            name, self._attr_icon = "pair_done", "mdi:check-circle-outline"
        else:
            name, self._attr_icon = "pair_idle", None
        self._attr_name = self.server.messages(name)

    async def async_press(self) -> None:
        self.server.open_pairing()


class UnpairButton(TrmnlEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, server: TrmnlServer) -> None:
        super().__init__(server, "unpair")

    async def async_press(self) -> None:
        await self.server.async_unpair()
