"""Home Assistant as the server of TRMNL displays."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .http import VIEWS
from .messages import async_load_messages
from .server import TrmnlConfigEntry, TrmnlServer
from .store import TrmnlStore

PLATFORMS = [
    Platform.BUTTON,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    for view in VIEWS:
        hass.http.register_view(view(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TrmnlConfigEntry) -> bool:
    store = TrmnlStore(hass, entry.entry_id)
    await store.async_load()
    server = entry.runtime_data = TrmnlServer(hass, entry, store, await async_load_messages(hass))
    server.async_start()
    entry.async_on_unload(server.async_stop)
    entry.async_on_unload(server.close_pairing)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if store.is_new:
        # Someone just added this device, so they want to pair it now.
        server.open_pairing()
        await store.async_save()
    return True


async def _async_reload(hass: HomeAssistant, entry: TrmnlConfigEntry) -> None:
    """Apply new options, without interrupting a pairing."""
    until = entry.runtime_data.pairing_until if entry.runtime_data.is_pairing else None
    if await hass.config_entries.async_reload(entry.entry_id) and until:
        entry.runtime_data.open_pairing(until)


async def async_unload_entry(hass: HomeAssistant, entry: TrmnlConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: TrmnlConfigEntry) -> None:
    await TrmnlStore(hass, entry.entry_id).async_remove()
