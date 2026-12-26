from __future__ import annotations

from typing import Any

import pytest

from custom_components.trmnl_local.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import AddDevice, SaveDashboard

ANSWERS = {"name": "Hallway", "view": "lovelace/auto", "show_time": False}


async def start(hass: HomeAssistant) -> dict[str, Any]:
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_setup(hass: HomeAssistant) -> None:
    form = await start(hass)
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(form["flow_id"], ANSWERS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hallway"
    assert result["options"] == {
        "view": "lovelace/auto",
        "show_time": False,
        "date_format": "automatic",
    }
    await hass.async_block_till_done()
    assert result["result"].runtime_data.is_pairing


async def test_choices(hass: HomeAssistant, save_dashboard: SaveDashboard) -> None:
    async def labels() -> dict[str, str]:
        form = await start(hass)
        options = form["data_schema"].schema["view"].config["options"]
        return {option["value"]: option["label"] for option in options}

    assert await labels() == {"lovelace/auto": "Overview"}
    await save_dashboard({"views": [{"title": "Home"}, {"title": "TRMNL", "path": "trmnl"}, {}]})
    assert await labels() == {
        "lovelace/0": "Overview › Home",
        "lovelace/trmnl": "Overview › TRMNL",
        "lovelace/2": "Overview › 3",
    }


@pytest.mark.parametrize(
    ("typed", "saved"),
    [
        ("https://ha.example/", "https://ha.example"),
        (" http://10.0.0.2:8123 ", "http://10.0.0.2:8123"),
        ("", None),
        ("ha.example", "invalid"),
        ("https://ha.example/lovelace", "invalid"),
        ("ftp://ha.example", "invalid"),
        ("http://[", "invalid"),
    ],
)
async def test_server_address(hass: HomeAssistant, typed: str, saved: str | None) -> None:
    form = await start(hass)
    answers = {**ANSWERS, "server": typed}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], answers)
    if saved == "invalid":
        assert result["errors"] == {"server": "invalid_server"}
        result = await hass.config_entries.flow.async_configure(form["flow_id"], ANSWERS)
        assert result["type"] is FlowResultType.CREATE_ENTRY
    else:
        assert result["options"].get("server") == saved


async def test_options(hass: HomeAssistant, add_device: AddDevice) -> None:
    entry = await add_device(low_battery_voltage=3.5)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    changed = {"view": "lovelace/auto", "show_time": False, "date_format": "month_day"}
    result = await hass.config_entries.options.async_configure(form["flow_id"], changed)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == changed
