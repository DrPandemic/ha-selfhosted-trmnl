from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.trmnl_local.const import DOMAIN
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

type AddDevice = Callable[..., Awaitable[MockConfigEntry]]
type SaveDashboard = Callable[[dict[str, Any]], Awaitable[None]]


@pytest.fixture(autouse=True)
def custom_integrations(recorder_db_url: str, enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/. The recorder must be chosen first."""


@pytest.fixture
async def add_device(hass: HomeAssistant) -> AddDevice:
    """Adds a TRMNL, as if someone had gone through the setup dialog."""
    await hass.config.async_set_time_zone("America/New_York")

    async def add(title: str = "TRMNL", **options: Any) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=title,
            options={"view": "lovelace/auto", "show_time": True, **options},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return add


@pytest.fixture
async def save_dashboard(hass: HomeAssistant) -> SaveDashboard:
    """Replaces the default dashboard, as its editor does."""
    assert await async_setup_component(hass, "lovelace", {})

    async def save(config: dict[str, Any]) -> None:
        dashboards = hass.data[LOVELACE_DATA].dashboards
        dashboard = dashboards.get("lovelace") or dashboards[None]
        await dashboard.async_save(config)
        await hass.async_block_till_done()

    return save
