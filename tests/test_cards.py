from __future__ import annotations

from datetime import timedelta
import io
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from PIL import Image, ImageOps
import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.trmnl_local import widgets as w
from custom_components.trmnl_local.auto_entities import find
from custom_components.trmnl_local.cards import Cards, async_build_view
from custom_components.trmnl_local.conditions import is_visible
from custom_components.trmnl_local.dashboards import DashboardNotFound, async_view
from custom_components.trmnl_local.home import Home
from custom_components.trmnl_local.messages import async_load_messages
from custom_components.trmnl_local.readings import Readings
from custom_components.trmnl_local.view import render
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import SaveDashboard

TEMPERATURE = {"unit_of_measurement": "°C", "device_class": "temperature"}


async def make_home(hass: HomeAssistant) -> Home:
    home = Home(hass, await async_load_messages(hass))
    await home.async_prepare()
    return home


@pytest.fixture
async def home(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> Home:
    freezer.move_to("2026-12-25T19:00:00+00:00")
    await hass.config.async_set_time_zone("America/New_York")
    for name in ("homeassistant", "sensor", "light", "binary_sensor", "weather"):
        assert await async_setup_component(hass, name, {})
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp", "brightness": 128})
    hass.states.async_set("light.spot", "off", {"friendly_name": "Spot"})
    hass.states.async_set("sensor.warm", "21.46", {**TEMPERATURE, "friendly_name": "Warm"})
    hass.states.async_set("sensor.cold", "-3", {**TEMPERATURE, "friendly_name": "Cold"})
    hass.states.async_set("sensor.gone", "unavailable", {"friendly_name": "Gone"})
    door = {"friendly_name": "Door", "device_class": "door"}
    hass.states.async_set("binary_sensor.door", "on", door)
    return await make_home(hass)


async def build(home: Home, **config: Any) -> Any:
    return await Cards(home).build(config)


def texts(rows: w.Rows) -> list[tuple[str, str]]:
    return [(row.name, row.value) for row in rows.rows]


# Entities


async def test_entities(home: Home) -> None:
    box = await build(
        home,
        type="entities",
        title="Title",
        entities=[
            "sensor.warm",
            {"entity": "sensor.cold", "name": "Outside"},
            {"type": "section", "label": "More"},
            "sensor.gone",
            "sensor.missing",
            "binary_sensor.door",
            "light.lamp",
            {"entity": "light.spot", "visibility": [{"condition": "state", "state": "on"}]},
        ],
    )
    assert box.title == "Title"
    assert texts(box.child) == [
        ("Warm", "21.46 °C"),
        ("Outside", "−3 °C"),
        ("More", ""),
        ("Gone", "–"),
        ("sensor.missing", "–"),
        ("Door", "Open"),
        ("Lamp", "50%"),
    ]
    assert box.child.rows[5].icon == "mdi:door-open"


async def test_conditions_and_filters_ignore_kept_readings(hass: HomeAssistant, home: Home) -> None:
    readings = Readings({"sensor.gone": {"value": "49", "misses": 1}})
    home = Home(hass, home.label, readings=readings)
    await home.async_prepare()
    assert home.get("sensor.gone").state == "49"
    gone = {"condition": "state", "entity": "sensor.gone", "state": "unavailable"}
    assert is_visible(home, [gone])
    exclude = [{"state": "unavailable"}]
    assert find(home, {"entities": ["sensor.gone"], "filter": {"exclude": exclude}}) == []


async def test_language(hass: HomeAssistant, home: Home) -> None:
    hass.config.language = "fr"
    home = await make_home(hass)
    assert (await build(home, type="tile", entity="sensor.warm")).state == "21,46 °C"
    assert (await build(home, type="tile", entity="light.lamp")).state == "50 %"
    message = await build(home, type="map")
    assert message.text == "map : ne peut pas être dessinée"


@pytest.mark.parametrize(
    ("date_format", "stamp", "other_day"),
    [
        (None, "12/25/26, 2:00\u202fPM", "Dec 24 2:00\u202fPM"),
        ("automatic", "12/25/26, 2:00\u202fPM", "Dec 24 2:00\u202fPM"),
        ("month_day", "12/25 2:00\u202fPM", "12/24 2:00\u202fPM"),
        ("day_month", "25/12 2:00\u202fPM", "24/12 2:00\u202fPM"),
        ("year_month_day", "2026-12-25 2:00\u202fPM", "2026-12-24 2:00\u202fPM"),
    ],
)
async def test_date_format(
    hass: HomeAssistant, home: Home, date_format: str | None, stamp: str, other_day: str
) -> None:
    home = Home(hass, home.label, date_format)
    await home.async_prepare()
    assert home.stamp() == stamp
    assert home.moment(home.now - timedelta(days=1)) == other_day


@pytest.mark.parametrize(
    ("config", "name", "state", "active"),
    [
        ({"entity": "light.lamp"}, "Lamp", "50%", True),
        ({"entity": "light.spot"}, "Spot", "Off", False),
        ({"entity": "light.lamp", "name": "Mine", "hide_state": True}, "Mine", "", True),
        ({"entity": "sensor.missing"}, "sensor.missing", "–", False),
        (
            {"entity": "sensor.warm", "state_content": ["state", "device_class"]},
            "Warm",
            "21.46 °C · temperature",
            False,
        ),
    ],
)
async def test_tile(
    home: Home, config: dict[str, Any], name: str, state: str, active: bool
) -> None:
    tile = await build(home, type="tile", **config)
    assert (tile.name, tile.state, tile.active) == (name, state, active)


async def test_gauge(home: Home) -> None:
    gauge = await build(
        home, type="gauge", entity="sensor.warm", min=0, max=50, severity={"green": 0, "red": 25}
    )
    assert gauge.fraction == pytest.approx(0.4292)
    assert gauge.marks == [0, 0.5]


# Weather

FORECAST = [
    {"datetime": "2026-12-25T20:00:00+00:00", "temperature": -1, "precipitation": 0},
    {
        "datetime": "2026-12-25T21:00:00+00:00",
        "temperature": -2,
        "precipitation": 2,
        "condition": "snowy",
    },
    {"datetime": "2026-12-25T22:00:00+00:00", "temperature": -4, "precipitation": 0},
]


@pytest.mark.parametrize(
    ("features", "asked", "used"), [(3, "hourly", "hourly"), (1, "hourly", "daily")]
)
async def test_weather(
    hass: HomeAssistant, home: Home, features: int, asked: str, used: str
) -> None:
    attributes = {"temperature": -1.4, "supported_features": features, "friendly_name": "Here"}
    hass.states.async_set("weather.here", "snowy", attributes)
    calls = async_mock_service(
        hass,
        "weather",
        "get_forecasts",
        response={"weather.here": {"forecast": FORECAST}},
        supports_response=SupportsResponse.ONLY,
    )
    card = await build(home, type="weather-forecast", entity="weather.here", forecast_type=asked)
    assert calls[0].data["type"] == used
    assert (card.temperature, card.text) == ("−1°", "Snowy")
    if used == "hourly":
        assert [value for _, value in card.chart.series[0].points] == [-1, -2, -4]
        (bar,) = card.chart.bars
        assert (bar.level, bar.dotted, bar.kind) == (0.5, True, "Snow")
    else:
        assert [day.high for day in card.forecast] == ["−1°", "−2°", "−4°"]


async def test_weather_from_a_sensor(hass: HomeAssistant, home: Home) -> None:
    data = {
        "updated": "2026-12-25T18:30:00+00:00",
        "temperature": -1,
        "feels_like": -7,
        "points": [["2026-12-25T00", -2], ["2026-12-25T12", -5], ["2026-12-26T00", -7]],
        "precipitation": [["2026-12-25T01", 3.2, 2], ["2026-12-25T02", 1, 0]],
    }
    config = {"type": "custom:trmnl-weather-card", "entity": "sensor.weather"}
    hass.states.async_set("sensor.weather", "ok", data)
    card = await build(home, **config)
    assert card.temperature == "−1°"
    assert len(card.chart.series[0].points) == 3
    assert [bar.dotted for bar in card.chart.bars] == [True, False]

    hass.states.async_set("sensor.weather", "ok", {**data, "updated": "2026-12-25T15:00:00+00:00"})
    assert (await build(home, **config)).temperature == "–"


# Cards that can't be drawn


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"type": "map"}, "map: can't be drawn"),
        ({"type": "custom:fancy-card"}, "fancy-card: can't be drawn"),
        ({}, "?: can't be drawn"),
        ({"type": "markdown", "content": "{{ 1 / 0 }}"}, "markdown: couldn't be drawn"),
        ({"type": "picture", "image": "/local/../secrets.yaml"}, "picture: couldn't be drawn"),
    ],
)
async def test_a_bad_card_says_so(home: Home, config: dict[str, Any], expected: str) -> None:
    assert (await build(home, **config)).text == expected


@pytest.mark.parametrize(
    "config",
    [
        {"type": "custom:wrapper", "card": {"type": "tile", "entity": "light.lamp"}},
        {"type": "custom:mushroom-light-card", "entity": "light.lamp"},
        {"type": "custom:button-card", "entity": "light.lamp", "name": "[[[ return 1 ]]]"},
        {
            "type": "conditional",
            "conditions": [{"entity": "light.lamp", "state": "on"}],
            "card": {"type": "tile", "entity": "light.lamp"},
        },
    ],
)
async def test_wrapped_and_custom_cards(home: Home, config: dict[str, Any]) -> None:
    tile = await build(home, **config)
    assert (tile.name, tile.state) == ("Lamp", "50%")


async def test_endless_nesting(home: Home) -> None:
    config: dict[str, Any] = {"type": "vertical-stack"}
    config["cards"] = [config]
    assert await Cards(home).build(config) is None


# auto-entities


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ({"include": [{"domain": "light"}]}, ["light.lamp", "light.spot"]),
        ({"include": [{"entity_id": "sensor.*"}], "exclude": [{"state": "unavailable"}]},
         ["sensor.cold", "sensor.warm"]),
        ({"include": [{"attributes": {"device_class": "temperature"}, "state": "> 0"}]},
         ["sensor.warm"]),
        ({"include": [{"entity_id": "/^light.*t$/"}]}, ["light.spot"]),
        ({"include": [{"domain": "light", "not": {"state": "on"}}]}, ["light.spot"]),
        ({"include": [{"or": [{"name": "Lamp"}, {"name": "Door"}]}]},
         ["binary_sensor.door", "light.lamp"]),
        ({"include": [{"domain": "light", "made_up": 1}]}, []),
        ({"include": [{"options": {"name": "x"}}]}, []),
        ({"template": "{{ ['light.spot', 'light.lamp'] }}"}, ["light.spot", "light.lamp"]),
        ({"include": [{"domain": "sensor", "state": "!= unavailable",
                       "sort": {"method": "state", "numeric": True, "reverse": True}}]},
         ["sensor.warm", "sensor.cold"]),
    ],
)  # fmt: skip
async def test_auto_entities(home: Home, rules: dict[str, Any], expected: list[str]) -> None:
    box = await build(home, type="custom:auto-entities", filter=rules, card={"type": "entities"})
    names = {state.entity_id: state.name for state in home.hass.states.async_all()}
    shown = [row.name for row in box.child.rows] if box else []
    assert shown == [names[entity] for entity in expected]


# Conditions


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ({"condition": "state", "entity": "light.lamp", "state": "on"}, True),
        ({"condition": "state", "entity": "light.lamp", "state": ["off", "on"]}, True),
        ({"condition": "state", "entity": "light.lamp", "state_not": "on"}, False),
        ({"condition": "state", "entity": "light.missing", "state": "on"}, False),
        ({"condition": "numeric_state", "entity": "sensor.warm", "above": 20, "below": 22}, True),
        ({"condition": "numeric_state", "entity": "sensor.warm", "above": "sensor.cold"}, True),
        ({"condition": "numeric_state", "entity": "sensor.gone", "above": 0}, False),
        ({"condition": "screen", "media_query": "(min-width: 768px)"}, True),
        ({"condition": "screen", "media_query": "(max-width: 767px)"}, False),
        ({"condition": "user", "users": ["x"]}, False),
        ({"condition": "time", "after": "13:00", "before": "15:00"}, True),
        ({"condition": "time", "after": "22:00", "before": "06:00"}, False),
        ({"condition": "time", "weekdays": ["fri"]}, True),
        ({"condition": "not", "conditions": [{"entity": "light.lamp", "state": "on"}]}, False),
        (
            {
                "condition": "or",
                "conditions": [
                    {"entity": "light.lamp", "state": "off"},
                    {"entity": "light.spot", "state": "off"},
                ],
            },
            True,
        ),
        ({"condition": "template", "value_template": "{{ is_state('light.lamp', 'on') }}"}, True),
    ],
)
async def test_conditions(home: Home, condition: dict[str, Any], expected: bool) -> None:
    assert is_visible(home, [condition]) is expected


# Views


async def test_generated_overview(hass: HomeAssistant, home: Home) -> None:
    kitchen = ar.async_get(hass).async_create("Kitchen")
    bedroom = ar.async_get(hass).async_create("Bedroom")
    registry = er.async_get(hass)
    for name, area, category in (
        ("Oven", kitchen, None),
        ("Bed", bedroom, None),
        ("Diagnostic", bedroom, er.EntityCategory.DIAGNOSTIC),
        ("Broken", bedroom, None),
    ):
        entry = registry.async_get_or_create("sensor", "test", name, entity_category=category)
        registry.async_update_entity(entry.entity_id, area_id=area.id)
        state = "unavailable" if name == "Broken" else "20"
        hass.states.async_set(entry.entity_id, state, {**TEMPERATURE, "friendly_name": name})
    view = await async_build_view(home, None)
    shown = [
        [getattr(cell.widget, "text", None) or cell.widget.name for cell in section.cells]
        for section in view.sections
    ]
    assert shown == [["Bedroom", "Bed"], ["Kitchen", "Oven"]]


async def test_empty_home(hass: HomeAssistant) -> None:
    view = await async_build_view(await make_home(hass), None)
    assert view.sections[0].cells[0].widget.lines[0][0] == "This view is empty"


@pytest.mark.parametrize("size", [(800, 480), (1872, 1404)])
@pytest.mark.parametrize("footer", ["12/25 2:00 PM", ""])
async def test_nothing_is_drawn_under_the_frame(
    home: Home, size: tuple[int, int], footer: str
) -> None:
    # Enough cards to fill the screen.
    cards = [{"type": "tile", "entity": "light.lamp"}] * 200
    view = await async_build_view(home, {"cards": cards})
    view.footer = footer
    image = Image.open(io.BytesIO(render(view, *size).png)).convert("L")
    drawn = ImageOps.invert(image).getbbox()
    assert size[1] - 80 * size[0] / 800 < drawn[3] <= size[1] - 12


async def test_too_many_cards(home: Home) -> None:
    cards = [{"type": "tile", "entity": "light.lamp"}] * 100
    drawing = render(await async_build_view(home, {"cards": cards}))
    assert 0 < drawing.hidden < 100


async def test_strange_configs_do_not_fail(home: Home) -> None:
    for config in (
        {"cards": None},
        {"cards": ["text", None, {"type": None}]},
        {"type": "sections", "sections": [None, {}, {"cards": None}]},
        {"type": "sidebar", "cards": [{"type": "tile", "entity": "light.lamp"}]},
        {"badges": ["light.lamp", None, {"entity": "x.y"}], "cards": []},
        {"type": "custom:grid-layout", "cards": [{"type": "tile", "entity": "light.lamp"}]},
    ):
        render(await async_build_view(home, config))


async def test_finding_a_view(hass: HomeAssistant, save_dashboard: SaveDashboard) -> None:
    assert await async_view(hass, "lovelace/auto") is None
    views = [{"title": "One"}, {"title": "Two", "path": "two"}, {"strategy": {"type": "x"}}]
    await save_dashboard({"views": views})
    assert await async_view(hass, "lovelace/0") == views[0]
    assert await async_view(hass, "lovelace/two") == views[1]
    assert await async_view(hass, "lovelace/2") is None
    assert await async_view(hass, "lovelace/auto") == views[0]
    for key in ("lovelace/9", "other/0"):
        with pytest.raises(DashboardNotFound):
            await async_view(hass, key)
