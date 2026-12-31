from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
import io
import json
import logging
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp.test_utils import TestClient
from freezegun.api import FrozenDateTimeFactory
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.trmnl_local.const import DOMAIN
from custom_components.trmnl_local.store import TrmnlStore
from custom_components.trmnl_local.view import render
from homeassistant.components import persistent_notification
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .conftest import AddDevice, SaveDashboard

MAC = "AA:BB:CC:DD:EE:FF"
RENDER = "custom_components.trmnl_local.server.render"
# 14:00 in New York, away from the sleep hours.
NOW = "2026-12-25T19:00:00+00:00"


@pytest.fixture
async def entry(
    hass: HomeAssistant, add_device: AddDevice, freezer: FrozenDateTimeFactory
) -> MockConfigEntry:
    freezer.move_to(NOW)
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
    return await add_device(low_battery_voltage=3.5)


@pytest.fixture
async def client(
    entry: MockConfigEntry, hass_client_no_auth: Callable[[], Awaitable[TestClient]]
) -> TestClient:
    return await hass_client_no_auth()


def notification(hass: HomeAssistant, entry: MockConfigEntry, kind: str) -> dict[str, Any] | None:
    found = persistent_notification._async_get_or_create_notifications(hass)
    return found.get(f"{DOMAIN}_{entry.entry_id}_{kind}")


async def press(hass: HomeAssistant, button: str) -> None:
    data = {"entity_id": f"button.{button}"}
    await hass.services.async_call("button", "press", data, blocking=True)


async def pair(
    hass: HomeAssistant, client: TestClient, mac: str = MAC, name: str = "trmnl"
) -> dict[str, str]:
    """Pair and return the headers the device sends from then on."""
    await press(hass, f"{name}_pair")
    answer = await client.get("/api/setup", headers={"ID": mac})
    assert answer.status == 200
    return {"ID": mac, "Access-Token": (await answer.json())["api_key"]}


async def display(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    answer = await client.get("/api/display", headers=headers)
    assert answer.status == 200
    return await answer.json()


def path(answer: dict[str, Any]) -> str:
    return urlsplit(answer["image_url"]).path


# Pairing


async def test_pairing_opens_once_when_the_device_is_added(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient
) -> None:
    message = notification(hass, entry, "pairing")
    assert message and "TRMNL" in message["title"]
    assert "8123" in message["message"]
    await hass.config_entries.async_reload(entry.entry_id)
    assert not entry.runtime_data.is_pairing
    assert (await client.get("/api/setup", headers={"ID": MAC})).status == 404


async def test_pairing(hass: HomeAssistant, entry: MockConfigEntry, client: TestClient) -> None:
    await press(hass, "trmnl_pair")
    answer = await client.get("/api/setup", headers={"ID": MAC})
    data = await answer.json()
    assert notification(hass, entry, "pairing") is None
    assert data["status"] == 200
    assert data["image_url"] == ""
    assert len(data["api_key"]) == 32
    assert data["friendly_id"]


async def test_pairing_closes_after_the_first_device(
    hass: HomeAssistant, client: TestClient
) -> None:
    headers = await pair(hass, client)
    for mac in (MAC, "11:22:33:44:55:66"):
        assert (await client.get("/api/setup", headers={"ID": mac})).status == 404
    await display(client, headers)


async def test_pairing_expires(
    hass: HomeAssistant, client: TestClient, freezer: FrozenDateTimeFactory
) -> None:
    await press(hass, "trmnl_pair")
    freezer.tick(timedelta(minutes=10))
    assert (await client.get("/api/setup", headers={"ID": MAC})).status == 404


async def test_the_button_shows_how_pairing_goes(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: TestClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    def shown() -> str:
        state = hass.states.get("button.trmnl_pair")
        registered = er.async_get(hass).async_get("button.trmnl_pair")
        assert state.name == f"TRMNL {registered.original_name}"
        return registered.original_name

    waiting = "Waiting for the TRMNL (10 minutes)"
    assert shown() == waiting  # It opens by itself when the device is added.
    freezer.tick(timedelta(minutes=10, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert shown() == "Pair"
    assert notification(hass, entry, "pairing") is None

    await press(hass, "trmnl_pair")
    assert shown() == waiting
    assert (await client.get("/api/setup", headers={"ID": MAC})).status == 200
    assert shown() == "Paired, press to pair again"
    await hass.config_entries.async_reload(entry.entry_id)
    assert shown() == "Paired, press to pair again"
    await press(hass, "trmnl_forget_device")
    assert shown() == "Pair"


async def test_changing_options_keeps_pairing_open(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient
) -> None:
    until = entry.runtime_data.pairing_until
    options = {**entry.options, "date_format": "month_day"}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    assert entry.runtime_data.pairing_until == until
    assert notification(hass, entry, "pairing")
    assert (await client.get("/api/setup", headers={"ID": MAC})).status == 200


@pytest.mark.parametrize("headers", [{}, {"ID": ""}, {"ID": "not a mac"}])
async def test_a_stray_request_does_not_use_up_the_pairing(
    hass: HomeAssistant, client: TestClient, headers: dict[str, str]
) -> None:
    await press(hass, "trmnl_pair")
    assert (await client.get("/api/setup", headers=headers)).status == 404
    assert (await client.get("/api/setup", headers={"ID": MAC})).status == 200


async def test_pairing_again_replaces_the_token(hass: HomeAssistant, client: TestClient) -> None:
    old = await pair(hass, client)
    new = await pair(hass, client)
    assert old["Access-Token"] != new["Access-Token"]
    assert (await client.get("/api/display", headers=old)).status == 401
    await display(client, new)


async def test_unpair(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)
    url = path(await display(client, headers))
    await press(hass, "trmnl_forget_device")
    assert (await client.get("/api/display", headers=headers)).status == 401
    assert (await client.get(url)).status == 404
    assert hass.states.get("sensor.trmnl_last_check_in").state == "unknown"


# Display


async def test_display(hass: HomeAssistant, client: TestClient) -> None:
    # The image has the address the device used.
    answer = await display(client, {**await pair(hass, client), "Host": "ha.example:8123"})
    name = answer.pop("filename")
    assert 0 < len(name) <= 31
    assert answer == {
        "status": 0,
        "image_url": f"http://ha.example:8123/api/trmnl_local/image/{name}.png",
        "refresh_rate": 1800,
        "reset_firmware": False,
        "update_firmware": False,
        "firmware_url": "",
        "special_function": "none",
    }
    image = await client.get(f"/api/trmnl_local/image/{name}.png")
    assert image.status == 200
    assert image.headers["Content-Type"] == "image/png"
    assert Image.open(io.BytesIO(await image.read())).size == (800, 480)


@pytest.mark.parametrize(
    "wrong",
    [
        {"ID": "11:22:33:44:55:66"},
        {"ID": ""},
        {"Access-Token": "wrong"},
        {"Access-Token": ""},
        {"Access-Token": "é"},
    ],
)
async def test_wrong_mac_or_token(
    hass: HomeAssistant, client: TestClient, wrong: dict[str, str]
) -> None:
    headers = {**await pair(hass, client), **wrong}
    assert (await client.get("/api/display", headers=headers)).status == 401
    assert (await client.post("/api/log", headers=headers, json={"logs": []})).status == 401
    assert hass.states.get("sensor.trmnl_last_check_in").state == "unknown"


async def test_nothing_works_before_pairing(client: TestClient) -> None:
    headers = {"ID": "", "Access-Token": ""}
    assert (await client.get("/api/display", headers=headers)).status == 401
    assert (await client.post("/api/log", headers=headers, json={"logs": []})).status == 401


async def test_refused_devices_are_not_failed_logins(
    hass: HomeAssistant, client: TestClient
) -> None:
    await client.get("/api/display")
    await hass.async_block_till_done()
    assert "http-login" not in persistent_notification._async_get_or_create_notifications(hass)


async def test_only_the_current_and_previous_images_are_served(
    hass: HomeAssistant, client: TestClient, freezer: FrozenDateTimeFactory
) -> None:
    headers = await pair(hass, client)
    urls = []
    for _ in range(3):
        urls.append(path(await display(client, headers)))
        freezer.tick(timedelta(minutes=1))
    assert len(set(urls)) == 3
    assert [(await client.get(url)).status for url in urls] == [404, 200, 200]


async def test_same_image_keeps_its_name(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)
    first, second = await display(client, headers), await display(client, headers)
    assert first["filename"] == second["filename"]


async def test_drawing_failure(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)
    with patch(RENDER, side_effect=RuntimeError("boom")):
        assert (await client.get("/api/display", headers=headers)).status == 503
    good = await display(client, headers)
    with patch(RENDER, side_effect=RuntimeError("boom")):
        assert await display(client, headers) == good


async def test_no_half_empty_screen_while_starting(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)
    hass.set_state(CoreState.starting)
    assert (await client.get("/api/display", headers=headers)).status == 503
    hass.set_state(CoreState.running)
    await display(client, headers)


async def test_check_in_sensors(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)
    await display(
        client, {**headers, "Battery-Voltage": "4.05", "RSSI": "-61", "FW-Version": "1.6.2"}
    )

    def state(name: str) -> str:
        return hass.states.get(f"sensor.trmnl_{name}").state

    assert state("battery_voltage") == "4.05"
    assert state("wi_fi_signal") == "-61"
    assert state("firmware") == "1.6.2"
    assert state("last_check_in") == NOW
    assert state("next_check_in") == "2026-12-25T19:30:00+00:00"

    await display(client, {**headers, "Battery-Voltage": "nan", "RSSI": "?"})
    assert state("battery_voltage") == state("wi_fi_signal") == "unknown"


# Logs


async def test_log(
    hass: HomeAssistant, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    headers = await pair(hass, client)
    body = {"logs": [{"message": "image\nfailed"}, {"level": "error"}, "bare text"]}
    assert (await client.post("/api/log", headers=headers, json=body)).status == 204
    for line in ("Device: image failed", "Device: (no message)", "Device: bare text"):
        assert line in caplog.messages


@pytest.mark.parametrize(
    "body", [b"", b"{", b"[]", b"null", b'{"logs": 3}', b"\xff", b"[" * 30_000]
)
async def test_malformed_log(hass: HomeAssistant, client: TestClient, body: bytes) -> None:
    # 204, or the device would send it again forever.
    headers = await pair(hass, client)
    assert (await client.post("/api/log", headers=headers, data=body)).status == 204


async def test_oversized_log(
    hass: HomeAssistant, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    headers = await pair(hass, client)
    body = json.dumps({"logs": [{"message": "x" * 33_000}]}).encode()
    assert (await client.post("/api/log", headers=headers, data=body)).status == 204
    assert "Dropped a device log over 32768 bytes" in caplog.messages
    assert "xxxx" not in caplog.text


async def test_token_is_never_logged(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = await pair(hass, client)
    token = headers["Access-Token"]
    await display(client, headers)
    await client.get("/api/display", headers={**headers, "ID": "wrong"})
    await client.post("/api/log", headers=headers, json={"logs": [{"message": f"key {token}"}]})
    await client.post("/api/log", headers=headers, data=token)
    with patch(RENDER, side_effect=RuntimeError("boom")):
        await display(client, headers)
    assert "Device: key ***" in caplog.messages
    # The test harness logs what it stores. Home Assistant doesn't.
    logged = [r for r in caplog.records if not r.name.startswith("pytest_homeassistant")]
    assert not [r for r in logged if token in caplog.handler.format(r)]
    assert token not in repr(entry.runtime_data.store.device)


# Unavailable sensors

SOIL = {"unit_of_measurement": "%", "state_class": "measurement", "friendly_name": "Soil"}


@pytest.fixture
async def shown(
    hass: HomeAssistant, client: TestClient, save_dashboard: SaveDashboard
) -> Callable[[], Awaitable[str]]:
    """Checks in and returns the value drawn for a dashboard's only sensor."""
    card = {"type": "entities", "entities": ["sensor.soil"]}
    await save_dashboard({"views": [{"path": "auto", "cards": [card]}]})
    headers = await pair(hass, client)

    async def check_in() -> str:
        with patch(RENDER, wraps=render) as drawn:
            await display(client, headers)
        box = drawn.call_args.args[0].sections[0].cells[0].widget
        return box.child.rows[0].value

    return check_in


async def test_a_sensor_shows_a_dash_at_the_tenth_miss_in_a_row(
    hass: HomeAssistant, shown: Callable[[], Awaitable[str]]
) -> None:
    hass.states.async_set("sensor.soil", "49", SOIL)
    assert await shown() == "49%"
    for missing in ("unavailable", "unknown", "unavailable"):
        hass.states.async_set("sensor.soil", missing, SOIL)
        assert [await shown() for _ in range(3)] == ["49%"] * 3
    assert await shown() == "–"
    assert await shown() == "–"
    hass.states.async_set("sensor.soil", "51", SOIL)
    assert await shown() == "51%"


async def test_a_reading_restarts_the_count(
    hass: HomeAssistant, shown: Callable[[], Awaitable[str]]
) -> None:
    for value in ("49", "50"):
        hass.states.async_set("sensor.soil", value, SOIL)
        await shown()
        hass.states.async_set("sensor.soil", "unavailable", SOIL)
        assert [await shown() for _ in range(9)] == [f"{value}%"] * 9


async def test_a_sensor_never_seen_shows_a_dash(
    hass: HomeAssistant, shown: Callable[[], Awaitable[str]]
) -> None:
    hass.states.async_set("sensor.soil", "unavailable", SOIL)
    assert await shown() == "–"


async def test_previews_do_not_count_as_misses(
    hass: HomeAssistant, entry: MockConfigEntry, shown: Callable[[], Awaitable[str]]
) -> None:
    hass.states.async_set("sensor.soil", "49", SOIL)
    await shown()
    hass.states.async_set("sensor.soil", "unavailable", SOIL)
    for _ in range(12):
        entry.runtime_data._preview = None
        await entry.runtime_data.async_preview()
    assert await shown() == "49%"


async def test_the_count_survives_a_restart(
    hass: HomeAssistant, entry: MockConfigEntry, shown: Callable[[], Awaitable[str]]
) -> None:
    hass.states.async_set("sensor.soil", "49", SOIL)
    await shown()
    hass.states.async_set("sensor.soil", "unavailable", SOIL)
    for _ in range(8):
        await shown()
    await hass.config_entries.async_reload(entry.entry_id)
    assert [await shown(), await shown()] == ["49%", "–"]


async def test_a_store_from_before_readings_loads(
    hass: HomeAssistant, entry: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    del hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["readings"]
    store = TrmnlStore(hass, entry.entry_id)
    await store.async_load()
    assert store.readings.as_dict() == {}


# Settings


async def test_settings_apply_at_the_next_check_in(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient, hass_storage: dict[str, Any]
) -> None:
    headers = await pair(hass, client)
    assert hass.states.get("number.trmnl_refresh_interval").state == "30"
    assert hass.states.get("switch.trmnl_sleep_at_night").state == "on"
    assert hass.states.get("time.trmnl_sleep_from").state == "23:00:00"
    assert hass.states.get("time.trmnl_sleep_until").state == "05:00:00"

    async def call(domain: str, service: str, entity: str, **data: Any) -> None:
        await hass.services.async_call(
            domain, service, {"entity_id": f"{domain}.trmnl_{entity}", **data}, blocking=True
        )

    await call("number", "set_value", "refresh_interval", value=45)
    assert (await display(client, headers))["refresh_rate"] == 45 * 60
    await call("time", "set_value", "sleep_from", time="13:00")
    await call("time", "set_value", "sleep_until", time="17:00")
    assert (await display(client, headers))["refresh_rate"] == 3 * 3600
    await call("switch", "turn_off", "sleep_at_night")
    assert (await display(client, headers))["refresh_rate"] == 45 * 60

    # What a restart would read back.
    store = TrmnlStore(hass, entry.entry_id)
    await store.async_load()
    assert store.settings == entry.runtime_data.store.settings
    assert store.settings.refresh_minutes == 45
    assert not store.settings.sleep
    assert store.device == entry.runtime_data.store.device
    assert store.check_in == entry.runtime_data.store.check_in
    assert (
        hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["settings"]["sleep_from"] == "13:00:00"
    )


async def test_device_page(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == "TRMNL"


async def test_preview_before_the_first_check_in(
    hass: HomeAssistant, client: TestClient, hass_client: Callable[[], Awaitable[TestClient]]
) -> None:
    assert hass.states.get("image.trmnl_screen") is not None
    answer = await (await hass_client()).get("/api/image_proxy/image.trmnl_screen")
    assert answer.status == 200
    assert Image.open(io.BytesIO(await answer.read())).size == (800, 480)


# Alerts


async def test_missed_check_ins(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient, freezer: FrozenDateTimeFactory
) -> None:
    headers = await pair(hass, client)
    await display(client, headers)
    # Expected at 14:30, 15:00 and 15:30, plus 5 minutes of grace.
    freezer.tick(timedelta(minutes=94))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert notification(hass, entry, "missed") is None
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert notification(hass, entry, "missed")
    await display(client, headers)
    assert notification(hass, entry, "missed") is None


async def test_sleep_is_not_a_missed_check_in(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient, freezer: FrozenDateTimeFactory
) -> None:
    headers = await pair(hass, client)
    freezer.move_to("2026-12-26T03:45:00+00:00")  # 22:45
    await display(client, headers)
    freezer.move_to("2026-12-26T11:04:00+00:00")  # 06:04, expected 05:00, 05:30, 06:00
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert notification(hass, entry, "missed") is None
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert notification(hass, entry, "missed")


async def test_low_battery(hass: HomeAssistant, entry: MockConfigEntry, client: TestClient) -> None:
    headers = await pair(hass, client)
    for voltage, expected in (("3.6", False), ("3.4", True), ("3.55", True), ("4.1", False)):
        await display(client, {**headers, "Battery-Voltage": voltage})
        assert bool(notification(hass, entry, "battery")) is expected


# Several devices, and changes to the dashboard


async def test_two_devices(
    hass: HomeAssistant, client: TestClient, add_device: AddDevice, save_dashboard: SaveDashboard
) -> None:
    await save_dashboard(
        {
            "views": [
                {"cards": [{"type": "tile", "entity": "light.lamp"}]},
                {"path": "two", "cards": [{"type": "markdown", "content": "Second"}]},
            ]
        }
    )
    second = await add_device("Kitchen", view="lovelace/two")
    other_mac = "11:22:33:44:55:66"
    one = await pair(hass, client)
    two = await pair(hass, client, other_mac, "kitchen")
    first, other = await display(client, one), await display(client, two)
    assert first["filename"] != other["filename"]
    for answer in (first, other):
        assert (await client.get(path(answer))).status == 200
    mixed = {"ID": MAC, "Access-Token": two["Access-Token"]}
    assert (await client.get("/api/display", headers=mixed)).status == 401

    # Pairing the first device with the second one's entry moves it there.
    moved = await pair(hass, client, MAC, "kitchen")
    assert (await client.get("/api/display", headers=one)).status == 401
    assert (await client.get("/api/display", headers=two)).status == 401
    await display(client, moved)
    assert second.runtime_data.store.device.mac == MAC


async def test_only_one_device_waits_for_pairing(
    hass: HomeAssistant, entry: MockConfigEntry, add_device: AddDevice
) -> None:
    second = await add_device("Kitchen")
    assert second.runtime_data.is_pairing
    assert not entry.runtime_data.is_pairing
    await press(hass, "trmnl_pair")
    assert entry.runtime_data.is_pairing
    assert not second.runtime_data.is_pairing


async def test_removing_a_device(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient, hass_storage: dict[str, Any]
) -> None:
    headers = await pair(hass, client)
    url = path(await display(client, headers))
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (await client.get("/api/display", headers=headers)).status == 401
    assert (await client.get(url)).status == 404
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


async def test_screen_size(hass: HomeAssistant, client: TestClient) -> None:
    headers = await pair(hass, client)

    async def size(**reported: str) -> tuple[int, int]:
        answer = await display(client, {**headers, **reported})
        image = await client.get(path(answer))
        return Image.open(io.BytesIO(await image.read())).size

    assert await size() == (800, 480)
    assert await size(Width="1872", Height="1404") == (1872, 1404)
    assert await size(Width="99999", Height="-1") == (1872, 1404)


async def test_server_address_option(
    hass: HomeAssistant, entry: MockConfigEntry, client: TestClient
) -> None:
    headers = await pair(hass, client)
    options = {**entry.options, "server": "https://ha.example"}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    assert entry.runtime_data.address == "https://ha.example"
    # The pairing survives a change of options.
    assert (await display(client, headers))["image_url"].startswith("https://ha.example/api/")


async def test_editing_the_dashboard_updates_the_preview(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: TestClient,
    save_dashboard: SaveDashboard,
    freezer: FrozenDateTimeFactory,
) -> None:
    before = await entry.runtime_data.async_preview()
    freezer.tick(timedelta(seconds=5))
    await save_dashboard({"views": [{"cards": [{"type": "markdown", "content": "Edited"}]}]})
    assert await entry.runtime_data.async_preview() != before
    assert hass.states.get("image.trmnl_screen").state == "2026-12-25T19:00:05+00:00"


async def test_a_missing_dashboard_still_shows_something(
    hass: HomeAssistant, client: TestClient, add_device: AddDevice
) -> None:
    await add_device("Gone", view="old-dashboard/0")
    answer = await display(client, await pair(hass, client, name="gone"))
    assert (await client.get(path(answer))).status == 200
