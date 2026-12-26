"""Preview of the screen."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([TrmnlImage(hass, entry.runtime_data)])


class TrmnlImage(TrmnlEntity, ImageEntity):
    _attr_content_type = "image/png"

    def __init__(self, hass: HomeAssistant, server: TrmnlServer) -> None:
        ImageEntity.__init__(self, hass)
        TrmnlEntity.__init__(self, server, "screen")

    @property
    def image_last_updated(self) -> datetime:
        return self.server.image_updated

    async def async_image(self) -> bytes:
        return await self.server.async_preview()
