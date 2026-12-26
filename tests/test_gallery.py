"""Draws a gallery of dashboards, with Home Assistant's demo entities.

Look at the result with: TRMNL_GALLERY=some/folder pytest tests/test_gallery.py
"""

from __future__ import annotations

from datetime import timedelta
import io
import math
import os
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import yaml

from custom_components.trmnl_local.cards import CUSTOM, HANDLERS, async_build_view
from custom_components.trmnl_local.home import Home
from custom_components.trmnl_local.messages import async_load_messages
from custom_components.trmnl_local.view import render
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

VIEWS = yaml.safe_load((Path(__file__).parent / "gallery.yaml").read_text())["views"]
SIZES = {"og": (800, 480), "x": (1872, 1404), "portrait": (480, 800)}
SOURCE = {"source": "recorder", "name": None}


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The demo integration leaves some behind."""
    return True


@pytest.fixture
async def demo(
    recorder_mock: Any, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> HomeAssistant:
    freezer.move_to("2026-12-25T19:00:00+00:00")
    await hass.config.async_set_time_zone("America/New_York")
    for name in ("homeassistant", "input_boolean", "demo", "sun"):
        config = {"input_boolean": {"guest_mode": None, "vacation": None}} if "_" in name else {}
        assert await async_setup_component(hass, name, {name: {}, **config})
    # Home Assistant saves the list on disk, where the next run would find it.
    saved = Path(hass.config.path(".shopping_list.json"))
    await hass.async_add_executor_job(lambda: saved.unlink(missing_ok=True))
    shopping = MockConfigEntry(domain="shopping_list")
    shopping.add_to_hass(hass)
    await hass.config_entries.async_setup(shopping.entry_id)
    await hass.async_block_till_done()
    for item in ("Milk", "Eggs", "Bread", "Coffee", "Apples"):
        await hass.services.async_call(
            "todo", "add_item", {"entity_id": "todo.shopping_list", "item": item}, blocking=True
        )
    await _add_history(hass)

    kitchen = ar.async_get(hass).async_create("Kitchen", icon="mdi:fridge")
    entities, devices = er.async_get(hass), dr.async_get(hass)
    for name in ("light.kitchen_lights", "sensor.outside_temperature", "climate.ecobee"):
        if (entry := entities.async_get(name)) and entry.device_id:
            devices.async_update_device(entry.device_id, area_id=kitchen.id)
    return hass


async def _add_history(hass: HomeAssistant) -> None:
    now = dt_util.utcnow()
    attributes = {
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "state_class": "measurement",
        "friendly_name": "Fake temperature",
    }
    switching = {
        "light.bed_light": ("on", "off"),
        "switch.ac": ("on", "off"),
        "lock.front_door": ("locked", "unlocked"),
    }
    for step in range(96, -1, -1):
        time = (now - timedelta(minutes=30 * step)).timestamp()
        value = f"{21 + 2 * math.sin(step / 8):.1f}"
        hass.states.async_set("sensor.fake_temperature", value, attributes, timestamp=time)
        for entity_id, values in switching.items():
            if step % 8 == 0:
                known = hass.states.get(entity_id)
                assert known
                state = values[step // 8 % 2]
                hass.states.async_set(entity_id, state, known.attributes, timestamp=time)
    energy = {"unit_of_measurement": "kWh", "device_class": "energy", "friendly_name": "Energy"}
    hass.states.async_set("sensor.fake_energy", "120", energy)

    top = now.replace(minute=0, second=0, microsecond=0)
    hours = [top - timedelta(hours=ago) for ago in range(8 * 24, 0, -1)]
    warm = [21 + 2 * math.sin(i / 12) for i in range(len(hours))]
    async_import_statistics(
        hass,
        {
            **SOURCE,
            "statistic_id": "sensor.fake_temperature",
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "unit_of_measurement": "°C",
            "unit_class": "temperature",
        },
        [
            {"start": hour, "mean": value, "min": value - 1, "max": value + 1}
            for hour, value in zip(hours, warm, strict=True)
        ],
    )
    used = [0.4 * i + math.sin(i / 9) for i in range(len(hours))]
    async_import_statistics(
        hass,
        {
            **SOURCE,
            "statistic_id": "sensor.fake_energy",
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "unit_of_measurement": "kWh",
            "unit_class": "energy",
        },
        [{"start": h, "state": v, "sum": v} for h, v in zip(hours, used, strict=True)],
    )
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()


async def test_gallery(demo: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    messages = await async_load_messages(demo)
    folder = os.environ.get("TRMNL_GALLERY")
    for config in [*VIEWS, None]:
        name = config["path"] if config else "overview"
        home = Home(demo, messages)
        await home.async_prepare()
        view = await async_build_view(home, config)
        view.footer = home.stamp()
        for size_name, size in SIZES.items():
            drawing = render(view, *size)
            assert Image.open(io.BytesIO(drawing.png)).size == size
            if size_name == "og":
                assert len(drawing.png) < 90_000
                assert not drawing.hidden, f"{drawing.hidden} cards of {name} didn't fit"
            if folder:
                target = Path(folder, f"{name}-{size_name}.png")
                await demo.async_add_executor_job(target.write_bytes, drawing.png)
    assert "Could not draw" not in caplog.text


def test_the_gallery_has_every_card() -> None:
    drawn = set()

    def visit(config: Any) -> None:
        if isinstance(config, dict):
            if kind := config.get("type"):
                drawn.add(CUSTOM.get(kind, kind))
            for value in config.values():
                visit(value)
        elif isinstance(config, list):
            for value in config:
                visit(value)

    visit(VIEWS)
    assert set(HANDLERS) - drawn == set()
