"""Turns dashboard cards into widgets.

Each `@card` function handles one or more of Home Assistant's card types. Custom
cards can't run here, but most wrap other cards or show entities, and those are
drawn as the closest built-in card.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.core import State
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util

from . import auto_entities, markdown, overview
from .conditions import is_visible
from .home import NOTHING, Home, to_number
from .view import FULL, Cell, Section, View
from .widgets import (
    Badges,
    Bar,
    Beside,
    BigValue,
    Block,
    Box,
    Centered,
    Chart,
    Forecast,
    Gauge,
    Glance,
    Heading,
    Message,
    Picture,
    Row,
    Rows,
    Segment,
    Series,
    Stack,
    Text,
    Tile,
    Timeline,
    Weather,
    Widget,
)

_LOGGER = logging.getLogger(__name__)

type Config = dict[str, Any]
type Handler = Callable[[Cards, Config], Awaitable[Widget | None]]

CARD_TIMEOUT = 8  # The device waits 15 seconds for the whole screen.
MAX_DEPTH = 8
MAX_ROWS = 14
MAX_POINTS = 300
FULL_BAR_MM = 4

# Columns out of 12 when the card doesn't say.
SPANS = {
    "alarm-panel": 6, "alert": 6, "area": 6, "button": 4, "clock": 6, "date": 6, "entity": 6,
    "entity-button": 4, "gauge": 6, "heading": FULL, "humidifier": 6, "light": 6,
    "media-control": 6, "sensor": 6, "statistic": 6, "thermostat": 6, "tile": 6,
    "toggle-group": 6,
}  # fmt: skip

# About Home Assistant itself, or only useful with a finger.
SKIPPED = {
    "discovered-devices", "empty-state", "energy-compare", "energy-date-selection", "error",
    "home-summary", "recovery-mode", "repairs", "shortcut", "starting", "updates",
}  # fmt: skip

# Popular custom cards that need more than a look at their entities.
CUSTOM = {
    "custom:apexcharts-card": "custom-apexcharts",
    "custom:auto-entities": "custom-auto-entities",
    "custom:bubble-card": "custom-bubble",
    "custom:mini-graph-card": "history-graph",
    "custom:mushroom-title-card": "custom-title",
    "custom:mushroom-template-card": "custom-template",
    "custom:mushroom-chips-card": "custom-chips",
    "custom:mushroom-climate-card": "thermostat",
    "custom:simple-thermostat": "thermostat",
    "custom:simple-weather-card": "weather-forecast",
    "custom:clock-weather-card": "weather-forecast",
    "custom:platinum-weather-card": "weather-forecast",
    "custom:weather-card": "weather-forecast",
    "custom:hourly-weather": "weather-forecast",
    "custom:trmnl-weather-card": "trmnl-weather",
}

# What a tile shows under the name, from the frontend's entity_content.ts.
DEFAULT_CONTENT = {
    "climate": ("state", "current_temperature"),
    "cover": ("state", "current_position"),
    "fan": ("percentage",),
    "humidifier": ("state", "current_humidity"),
    "light": ("brightness",),
    "media_player": ("media_title",),
    "timer": ("remaining_time",),
    "valve": ("state", "current_position"),
}

HANDLERS: dict[str, Handler] = {}


def card(*types: str) -> Callable[[Handler], Handler]:
    def register(handler: Handler) -> Handler:
        HANDLERS.update(dict.fromkeys(types, handler))
        return handler

    return register


async def async_build_view(home: Home, config: Config | None) -> View:
    """Everything needed to draw a view. `None` is a generated dashboard."""
    if config is None:
        config = overview.generate(home)
    return await Cards(home).view(config)


class Cards:
    """Builds the widgets of one view."""

    def __init__(self, home: Home) -> None:
        self.home = home

    # Views

    async def view(self, config: Config) -> View:
        kind = config.get("type") or ("panel" if config.get("panel") else "masonry")
        badges = self.badges(config.get("badges"))
        header = (config.get("header") or {}).get("card")
        heading = await self.build(header) if header else None
        if kind == "sections":
            configs = list(config.get("sections") or [])
            configs += (config.get("sidebar") or {}).get("sections") or []
            built = await asyncio.gather(*(self.section(section) for section in configs))
            sections = [section for section in built if section and section.cells]
            view = View("sections", sections, max_columns=int(config.get("max_columns") or 4))
        else:
            view = await self._cards_view(kind, config)
        view.badges, view.header = badges, heading
        if not any(section.cells for section in view.sections) and not (badges or heading):
            view = message_view(self.home, "empty_view")
        return view

    async def _cards_view(self, kind: str, config: Config) -> View:
        configs = [c for c in config.get("cards") or [] if isinstance(c, dict)]
        layout = config.get("layout") or {}
        weights: list[float] = []
        areas: list[list[str]] = []
        if kind == "sidebar":
            weights = [2, 1]
        elif kind == "custom:grid-layout":
            weights = _grid_columns(str(layout.get("grid-template-columns") or ""))
            quoted = re.findall(r"""["']([^"']+)["']""", str(layout.get("grid-template-areas")))
            areas = [line.split() for line in quoted] or [
                line.split() for line in str(layout.get("grid-template-areas") or "").splitlines()
            ]
        cells = await asyncio.gather(*(self.cell(c) for c in configs))
        for index, (c, cell) in enumerate(zip(configs, cells, strict=True)):
            if not (cell and weights):
                continue
            placed = c.get("view_layout") or {}
            if kind == "sidebar":
                cell.column = 1 if placed.get("position") == "sidebar" else 0
            else:
                cell.column = _grid_column(placed, areas, index, len(weights))
        section = Section([cell for cell in cells if cell])
        if weights:
            return View("columns", [section], weights=weights)
        return View("panel" if kind == "panel" else "masonry", [section])

    async def section(self, config: Any) -> Section | None:
        if not isinstance(config, dict) or not is_visible(self.home, config.get("visibility")):
            return None
        if "strategy" in config:
            return None
        cells = await asyncio.gather(*(self.cell(c) for c in config.get("cards") or []))
        found = [cell for cell in cells if cell]
        # A heading whose cards are all hidden says nothing.
        if all(isinstance(cell.widget, Heading) and not cell.widget.badges for cell in found):
            found = found if len(config.get("cards") or []) == len(found) else []
        if found and (title := config.get("title")):
            found.insert(0, Cell(Heading(str(title)), FULL))
        return Section(found, max(1, int(config.get("column_span") or 1)))

    async def cell(self, config: Any) -> Cell | None:
        if not isinstance(config, dict) or (widget := await self.build(config)) is None:
            return None
        options = config.get("grid_options") or {}
        span = options.get("columns")
        if span is None and (old := (config.get("layout_options") or {}).get("grid_columns")):
            span = old * 3 if isinstance(old, int) else old
        if span is None:
            span = SPANS.get(self._type(config), 12)
        return Cell(widget, FULL if span == "full" else max(1, min(int(span), FULL)))

    def badges(self, configs: Any) -> list[tuple[str | None, str, bool]]:
        found = []
        for item in configs or []:
            config = {"entity": item} if isinstance(item, str) else item
            if not isinstance(config, dict):
                continue
            state = self.home.get(config.get("entity"))
            if state is None or not is_visible(
                self.home, config.get("visibility"), state.entity_id
            ):
                continue
            texts = []
            if config.get("show_name"):
                texts.append(self.home.name(state, config.get("name")))
            if config.get("show_state", True):
                texts.append(self.content(state, config.get("state_content") or "state"))
            icon = self.home.icon(state, config.get("icon"))
            shown = icon if config.get("show_icon", True) else None
            text = " · ".join(text for text in texts if text)
            found.append((shown, text, state.domain != "person" and self.home.is_active(state)))
        return found

    # Cards

    @staticmethod
    def _type(config: Config) -> str:
        kind = str(config.get("type") or "")
        return CUSTOM.get(kind, kind)

    async def build(self, config: Any, depth: int = 0) -> Widget | None:
        """One card, or None if it is hidden. Never fails because of a card."""
        if not isinstance(config, dict) or config.get("disabled") or depth > MAX_DEPTH:
            return None
        entity = config.get("entity")
        if not is_visible(self.home, config.get("visibility"), entity):
            return None
        kind = self._type(config)
        if kind in SKIPPED:
            return None
        handler = HANDLERS.get(kind)
        if handler is None and kind.startswith("custom:"):
            handler = Cards.custom
        if handler is None:
            return Message(self.home.label("unsupported_card", card=kind or "?"))
        try:
            async with asyncio.timeout(CARD_TIMEOUT):
                return await handler(self, {**config, "_depth": depth})
        except Exception as error:  # noqa: BLE001 One bad card must not hide the others.
            _LOGGER.warning("Could not draw a %s card: %s", kind, error or type(error).__name__)
            return Message(self.home.label("failed_card", card=kind), "mdi:alert-circle-outline")

    async def children(self, config: Config, key: str = "cards") -> list[Widget]:
        configs = config.get(key) or []
        depth = config["_depth"] + 1
        built = await asyncio.gather(*(self.build(c, depth) for c in configs))
        return [widget for widget in built if widget]

    async def custom(self, config: Config) -> Widget | None:
        """The closest thing to a custom card."""
        if isinstance(nested := config.get("card"), dict) and nested.get("type"):
            return await self.build(nested, config["_depth"] + 1)
        if config.get("cards"):
            return Stack(await self.children(config))
        if config.get("entities"):
            return await HANDLERS["entities"](self, config)
        if self.home.get(config.get("entity")):
            named = {k: v for k, v in config.items() if k in ("entity", "name", "icon")}
            # Many custom cards accept templates here, which would show as code.
            named = {k: v for k, v in named.items() if "{{" not in str(v) and "[[[" not in str(v)}
            return await HANDLERS["tile"](self, named)
        return Message(self.home.label("unsupported_card", card=str(config["type"])[7:]))

    # Shared pieces

    def content(self, state: State, spec: Any) -> str:
        """The text for `state_content`: state, attributes and times."""
        parts = [part for part in (spec if isinstance(spec, list) else [spec]) if part]
        texts = [self._content_part(state, part) for part in parts]
        return " · ".join(text for text in texts if text)

    def _content_part(self, state: State, part: Any) -> str:
        home = self.home
        if isinstance(part, dict):
            match part.get("type"):
                case "text":
                    return str(part.get("text") or "")
                case "name":
                    return home.name(state, [{"type": part.get("name")}])
                case "attribute":
                    return home.attribute(state, str(part.get("attribute")))
                case "entity_id":
                    return state.entity_id
            part = part.get("state") or "state"
        match str(part).replace("-", "_"):
            case "state":
                return home.display(state)
            case "last_changed":
                return home.moment(state.last_changed)
            case "last_updated":
                return home.moment(state.last_updated)
            case "last_triggered":
                return home.attribute(state, "last_triggered")
            case "name":
                return home.name(state)
            case "area_name" | "device_name" | "floor_name" as kind:
                return home.name(state, [{"type": kind.removesuffix("_name")}])
            case "entity_id":
                return state.entity_id
            case "install_status":
                return home.display(state)
            case "remaining_time":
                ends = dt_util.parse_datetime(str(state.attributes.get("finishes_at")))
                running = state.state == "active" and ends
                return home.time(ends) if running else home.display(state)
        return home.attribute(state, str(part))

    def brief(self, state: State | None) -> str:
        """The state as tiles and lists show it."""
        if state is None or state.state in ("unavailable", "unknown"):
            return NOTHING
        if state.domain in ("light", "fan", "climate", "media_player") and (
            not self.home.is_active(state) and state.state in ("off", "standby", "idle")
        ):
            return self.home.display(state)
        spec = list(DEFAULT_CONTENT.get(state.domain, ("state",)))
        return self.content(state, spec) or self.home.display(state)

    def tile(self, config: Config, **changes: Any) -> Tile:
        home = self.home
        state = home.get(config.get("entity"))
        name = home.name(state, config.get("name"), str(config.get("entity") or ""))
        text = self.brief(state)
        if state and (primary := config.get("primary")):
            name = self.content(state, primary)
        if state and (spec := config.get("secondary") or config.get("state_content")):
            text = self.content(state, spec)
        if config.get("hide_state") or config.get("secondary") is False:
            text = ""
        tile = Tile(
            name,
            text,
            home.icon(state, config.get("icon")),
            home.is_active(state),
            bool(config.get("vertical")),
        )
        for key, value in changes.items():
            setattr(tile, key, value)
        return tile

    def entity_configs(self, config: Config, key: str = "entities") -> list[Config]:
        """The card's entities, visible ones only, always as dictionaries."""
        found = []
        for item in config.get(key) or []:
            entity = {"entity": item} if isinstance(item, str) else item
            if isinstance(entity, dict) and is_visible(
                self.home, entity.get("visibility"), entity.get("entity")
            ):
                found.append(entity)
        return found

    def row(self, config: Config) -> Row | None:
        """One line of an entities card."""
        home = self.home
        kind = config.get("type") or ""
        match kind:
            case "divider":
                return Row(kind="divider")
            case "section":
                return Row(str(config.get("label") or ""), kind="section")
            case "text":
                return Row(str(config.get("name")), str(config.get("text")), config.get("icon"))
            case "weblink":
                name = config.get("name") or config.get("url")
                return Row(str(name), icon=config.get("icon") or "mdi:link")
            case "conditional":
                if not is_visible(home, config.get("conditions")):
                    return None
                nested = config.get("row")
                return self.row(nested) if isinstance(nested, dict) else None
            case "button" | "buttons" | "call-service" | "perform-action" | "cast":
                return None
        state = home.get(config.get("entity"))
        name = home.name(state, config.get("name"), str(config.get("entity") or ""))
        if state is None:
            return Row(name, NOTHING, home.icon(None, config.get("icon")))
        if kind == "attribute" or config.get("attribute"):
            value = home.attribute(state, str(config.get("attribute"))) or NOTHING
            text = f"{config.get('prefix') or ''}{value}{config.get('suffix') or ''}"
        elif state.domain in ("scene", "script", "button", "input_button"):
            text = ""  # The frontend has a button here.
        else:
            text = self.brief(state)
        secondary = config.get("secondary") or config.get("secondary_info")
        return Row(
            name,
            text,
            home.icon(state, config.get("icon")),
            self.content(state, secondary) if secondary else "",
            home.is_active(state),
        )


# Entities


@card("entities")
async def _entities(cards: Cards, config: Config) -> Widget | None:
    rows = [row for item in cards.entity_configs(config) if (row := cards.row(item))]
    if not rows and not config.get("title"):
        return None
    if config.get("show_icon") is False:
        for row in rows:
            row.icon = None
    return Box(Rows(rows), str(config.get("title") or ""), config.get("icon"))


@card("glance")
async def _glance(cards: Cards, config: Config) -> Widget:
    home = cards.home
    cells = []
    for item in cards.entity_configs(config):
        state = home.get(item.get("entity"))
        name = home.name(state, item.get("name"), str(item.get("entity")))
        shows_state = config.get("show_state", True) and item.get("show_state", True)
        if state and item.get("show_last_changed"):
            text = home.moment(state.last_changed)
        else:
            text = cards.brief(state)
        cells.append(
            (
                home.icon(state, item.get("icon")),
                name if config.get("show_name", True) else "",
                text if shows_state else "",
                home.is_active(state),
            )
        )
    return Box(Glance(cells, int(config.get("columns") or 5)), str(config.get("title") or ""))


@card("tile", "alarm-panel", "alert", "light")
async def _tile(cards: Cards, config: Config) -> Widget:
    return cards.tile(config)


@card("media-control")
async def _media(cards: Cards, config: Config) -> Widget:
    state = cards.home.get(config.get("entity"))
    tile = cards.tile(config)
    if state and (title := state.attributes.get("media_title")):
        artist = state.attributes.get("media_artist") or state.attributes.get("media_series_title")
        tile.state = f"{artist} – {title}" if artist else str(title)
    return tile


@card("button", "entity-button")
async def _button(cards: Cards, config: Config) -> Widget:
    state = cards.home.get(config.get("entity"))
    tile = cards.tile(config, vertical=True)
    if state is None:
        tile.icon = config.get("icon") or "mdi:gesture-tap-button"
        tile.name = str(config.get("name") or "")
    if not config.get("show_state"):
        tile.state = ""
    if config.get("show_name") is False:
        tile.name = ""
    return tile


@card("toggle-group")
async def _toggle_group(cards: Cards, config: Config) -> Widget:
    states = [s for item in config.get("entities") or [] if (s := cards.home.get(item))]
    active = sum(cards.home.is_active(state) for state in states)
    icon = config.get("icon") or (cards.home.icon(states[0]) if states else None)
    return Tile(str(config.get("title") or ""), f"{active}/{len(states)}", icon, active > 0)


@card("area")
async def _area(cards: Cards, config: Config) -> Widget | None:
    home = cards.home
    area = home.areas.async_get_area(str(config.get("area")))
    if area is None:
        return None
    states = [
        s
        for s in home.hass.states.async_all()
        if (a := home.area_of(s.entity_id)) and a.id == area.id
    ]
    texts = []
    for kind in config.get("sensor_classes") or ["temperature", "humidity"]:
        chosen = home.get(getattr(area, f"{kind}_entity_id", None))
        matching = [
            s
            for s in states
            if s.domain == "sensor"
            and s.attributes.get("device_class") == kind
            and to_number(s.state) is not None
        ]
        if found := chosen or next(iter(matching), None):
            texts.append(home.display(found))
    lit = any(s.domain == "light" and s.state == "on" for s in states)
    name = str(config.get("name") or area.name)
    icon = area.icon or "mdi:texture-box"
    return Tile(name, " · ".join(texts), icon, lit, bool(config.get("vertical")))


@card("plant-status")
async def _plant(cards: Cards, config: Config) -> Widget:
    home = cards.home
    state = home.get(config.get("entity"))
    name = home.name(state, config.get("name"), str(config.get("entity")))
    icons = {
        "moisture": "mdi:water",
        "temperature": "mdi:thermometer",
        "brightness": "mdi:white-balance-sunny",
        "conductivity": "mdi:sprout",
        "battery": "mdi:battery",
    }
    rows = []
    if state:
        units = state.attributes.get("unit_of_measurement_dict") or {}
        for key, icon in icons.items():
            if (value := to_number(state.attributes.get(key))) is not None:
                text = home.with_unit(home.number(value, 0), units.get(key))
                rows.append(Row(key.capitalize(), text, icon))
        if state.state == "problem":
            rows.append(Row(str(state.attributes.get("problem")), "", "mdi:alert"))
    return Box(Rows(rows or [Row(home.display(state))]), name)


@card("distribution")
async def _distribution(cards: Cards, config: Config) -> Widget:
    home = cards.home
    found = []
    for item in cards.entity_configs(config):
        state = home.get(item.get("entity"))
        value = to_number(state.state) if state else None
        if value is not None and value > 0:
            found.append((value, home.name(state, item.get("name")), home.display(state)))
    total = sum(value for value, _, _ in found) or 1
    rows = [Row(name, text, level=value / total) for value, name, text in sorted(found)[::-1]]
    return Box(Rows(rows[:MAX_ROWS]), str(config.get("title") or ""))


# Numbers


@card("entity", "sensor")
async def _entity(cards: Cards, config: Config) -> Widget:
    home = cards.home
    state = home.get(config.get("entity"))
    name = home.name(state, config.get("name"), str(config.get("entity")))
    if state and (attribute := config.get("attribute")):
        value, unit = home.attribute(state, attribute) or NOTHING, ""
    else:
        value, unit = home.value(state)
    widget = BigValue(name, value, str(config.get("unit") or unit))
    widget.icon = home.icon(state, config.get("icon"))
    if state and config.get("graph") == "line":
        start = home.now - timedelta(hours=float(config.get("hours_to_show") or 24))
        changes = await home.async_history([state.entity_id], start)
        widget.line = _thin(changes.get(state.entity_id, []))
    return widget


@card("gauge")
async def _gauge(cards: Cards, config: Config) -> Widget:
    home = cards.home
    state = home.get(config.get("entity"))
    name = home.name(state, config.get("name"), str(config.get("entity")))
    attribute = config.get("attribute")
    raw = state and (state.attributes.get(attribute) if attribute else state.state)
    value = to_number(raw)
    low, high = to_number(config.get("min")) or 0, to_number(config.get("max"))
    high = 100 if high is None or high <= low else high
    if value is None or state is None:
        return Gauge(name, NOTHING, 0)
    if attribute:
        text = home.attribute(state, attribute)
    else:
        number, unit = home.value(state)
        text = home.with_unit(number, config.get("unit") or unit)
    marks = [to_number(s.get("from")) for s in config.get("segments") or [] if isinstance(s, dict)]
    marks = marks or [to_number(v) for v in (config.get("severity") or {}).values()]
    return Gauge(
        name,
        text,
        (value - low) / (high - low),
        [(mark - low) / (high - low) for mark in marks if mark is not None],
    )


@card("thermostat", "humidifier")
async def _climate(cards: Cards, config: Config) -> Widget:
    home = cards.home
    state = home.get(config.get("entity"))
    name = home.name(state, config.get("name"), str(config.get("entity")))
    if state is None:
        return BigValue(name, NOTHING)
    if state.domain == "humidifier":
        current, target = "current_humidity", home.attribute(state, "humidity")
        action = state.attributes.get("action") and home.attribute(state, "action")
    else:
        current, target = "current_temperature", home.attribute(state, "temperature")
        low, high = (home.attribute(state, f"target_temp_{end}") for end in ("low", "high"))
        target = target or (f"{low} – {high}" if low and high else "")
        action = state.attributes.get("hvac_action") and home.attribute(state, "hvac_action")
    value = home.attribute(state, current)
    note = action or home.display(state)
    if target and value and state.state != "off":
        note = f"{note} → {target}"
    return BigValue(name, value or target or NOTHING, icon=home.icon(state), note=note)


@card("statistic")
async def _statistic(cards: Cards, config: Config) -> Widget:
    home = cards.home
    entity = str(config.get("entity"))
    state = home.get(entity)
    name = home.name(state, config.get("name"), entity)
    kind = str(config.get("stat_type") or "mean")
    start, end = _period(home, config.get("period") or {})
    rows = await home.async_statistics({entity}, start, end, "hour")
    values = [v for row in rows.get(entity, []) if (v := to_number(row.get(kind))) is not None]
    unit = (state.attributes.get("unit_of_measurement") if state else "") or ""
    icon = home.icon(state, config.get("icon"))
    if not values:
        return BigValue(name, NOTHING, icon=icon)
    combine = {
        "min": min,
        "max": max,
        "mean": lambda v: sum(v) / len(v),
        "change": sum,
    }.get(kind, lambda v: v[-1])
    return BigValue(name, home.number(combine(values), 1), str(config.get("unit") or unit), icon)


def _period(home: Home, config: Config) -> tuple[datetime, datetime | None]:
    if rolling := config.get("rolling_window"):
        ago = timedelta(**(rolling.get("offset") or {}))
        end = home.now + ago
        return end - timedelta(**(rolling.get("duration") or {"days": 1})), end
    if fixed := config.get("fixed_period"):
        start, end = (dt_util.parse_datetime(str(fixed.get(k))) for k in ("start", "end"))
        if start:
            return dt_util.as_utc(start), end and dt_util.as_utc(end)
    calendar = config.get("calendar") or {}
    today = home.now.date()
    offset = int(calendar.get("offset") or 0)

    def start_of(shift: int) -> datetime:
        match calendar.get("period", "day"):
            case "hour":
                hour = home.now.replace(minute=0, second=0, microsecond=0)
                return hour + timedelta(hours=shift)
            case "week":
                day = today - timedelta(days=today.weekday()) + timedelta(weeks=shift)
            case "month":
                months = today.year * 12 + today.month - 1 + shift
                day = today.replace(year=months // 12, month=months % 12 + 1, day=1)
            case "year":
                day = today.replace(year=today.year + shift, month=1, day=1)
            case _:
                day = today + timedelta(days=shift)
        return dt_util.start_of_local_day(day)

    return start_of(offset), start_of(offset + 1)


# Charts


@card("history-graph")
async def _history(cards: Cards, config: Config) -> Widget:
    home = cards.home
    hours = to_number(config.get("hours_to_show") or config.get("hours")) or 24
    start = home.now - timedelta(hours=hours)
    named = {}
    for item in cards.entity_configs(config):
        if state := home.get(item.get("entity")):
            named[state.entity_id] = home.name(state, item.get("name"))
    changes = await home.async_history(named, start)
    span = (start.timestamp(), home.now.timestamp())
    ticks = home.ticks(start, home.now)

    by_unit: dict[str, list[Series]] = {}
    lanes: list[tuple[str, list[Segment]]] = []
    for entity_id, name in named.items():
        state = home.hass.states.get(entity_id)
        points = changes.get(entity_id, [])
        if home.is_numeric(state) or any("unit_of_measurement" in s for s in [state.attributes]):
            unit = str(state.attributes.get("unit_of_measurement") or "")
            series = Series(_thin(points), name, value=home.display(state))
            by_unit.setdefault(unit, []).append(series)
        else:
            lanes.append((name, _segments(home, state, points)))

    title = str(config.get("title") or config.get("name") or "")
    parts: list[Widget] = [
        Chart(
            series,
            *span,
            ticks,
            home.number,
            home.with_unit("", unit),
            least=90 if len(by_unit) > 1 else 130,
        )
        for unit, series in by_unit.items()
    ]
    if lanes:
        parts.append(Timeline(lanes, *span, ticks))
    if not parts:
        return Message(home.label("no_history"))
    return Box(parts[0] if len(parts) == 1 else Stack(parts), title)


def _segments(home: Home, state: State, points: list[tuple[float, str]]) -> list[Segment]:
    shades: dict[str, int] = {}
    segments: list[Segment] = []
    for (time, value), (end, _) in zip(points, points[1:], strict=False):
        if segments and segments[-1].text == home.translate(state, value):
            segments[-1].end = end
            continue
        if value in ("unavailable", "unknown"):
            shade, text = 3, ""
        else:
            text = home.translate(state, value)
            fake = State(state.entity_id, value, state.attributes)
            if home.is_active(fake) or value not in ("off", "closed", "not_home", "idle"):
                shade = shades.setdefault(value, (0, 2, 3)[len(shades) % 3])
            else:
                shade = 1
        segments.append(Segment(time, end, text, shade))
    return segments


@card("statistics-graph")
async def _statistics(cards: Cards, config: Config) -> Widget:
    home = cards.home
    days = to_number(config.get("days_to_show")) or 30
    period = config.get("period")
    if period in (None, "auto"):
        period = "hour" if days <= 4 else "day" if days <= 90 else "month"
    start = home.now - timedelta(days=days)
    names = {}
    for item in cards.entity_configs(config):
        entity = str(item.get("entity"))
        names[entity] = home.name(home.get(entity), item.get("name"), entity)
    rows = await home.async_statistics(set(names), start, None, str(period))
    wanted = config.get("stat_types") or ["mean", "change", "state"]
    wanted = [wanted] if isinstance(wanted, str) else wanted
    series, unit = [], ""
    for entity, name in names.items():
        found = rows.get(entity, [])
        kind = next((k for k in wanted if any(row.get(k) is not None for row in found)), None)
        if kind is None:
            continue
        points = [(float(row["start"]), to_number(row.get(kind))) for row in found]
        series.append(Series(points, name))
        state = home.get(entity)
        unit = unit or (state.attributes.get("unit_of_measurement") if state else "") or ""
    if not series:
        return Message(home.label("no_history"))
    chart = Chart(
        series,
        start.timestamp(),
        home.now.timestamp(),
        home.ticks(start, home.now),
        home.number,
        home.with_unit("", str(config.get("unit") or unit)),
    )
    if len(series) == 1 and str(config.get("chart_type") or "line").startswith("bar"):
        _as_bars(chart, series[0], {"5minute": 300, "hour": 3600, "day": 86400}.get(period))
    return Box(chart, str(config.get("title") or ""))


def _as_bars(chart: Chart, series: Series, length: int | None) -> None:
    known = [(time, value) for time, value in series.points if value is not None]
    highest = max((value for _, value in known), default=0)
    if highest <= 0 or min(value for _, value in known) < 0:
        return  # Lines handle negative values better.
    ends = [time for time, _ in known[1:]] + [chart.end]
    chart.high = highest * 1.1
    chart.low = 0
    chart.bars = [
        Bar(time, min(time + length, chart.end) if length else end, value / chart.high)
        for (time, value), end in zip(known, ends, strict=True)
    ]
    chart.series = [Series([], series.name)]


def _thin(points: list[tuple[float, str]]) -> list[tuple[float, float | None]]:
    """Numbers only, and no more points than the screen can show."""
    values = [(time, to_number(value)) for time, value in points]
    if len(values) <= MAX_POINTS:
        return values
    start, end = values[0][0], values[-1][0]
    width = (end - start) / MAX_POINTS or 1
    buckets: dict[int, list[tuple[float, float | None]]] = {}
    for time, value in values:
        buckets.setdefault(int((time - start) / width), []).append((time, value))
    thinned: list[tuple[float, float | None]] = []
    for bucket in buckets.values():
        known = [value for _, value in bucket if value is not None]
        thinned.append((bucket[0][0], sum(known) / len(known) if known else None))
    return thinned


# Weather


@card("weather-forecast")
async def _weather(cards: Cards, config: Config) -> Widget:
    home = cards.home
    state = home.get(config.get("entity"))
    if state is None or state.domain != "weather":
        return Message(home.label("missing_entity", entity=str(config.get("entity"))))
    night = home.hass.states.is_state("sun.sun", "below_horizon")
    unit = "°"

    def degrees(value: Any) -> str:
        number = to_number(value)
        return NOTHING if number is None else f"{home.number(number, 0)}{unit}"

    widget = Weather(
        state.state,
        night,
        degrees(state.attributes.get("temperature")),
        text=home.display(state),
        name=home.name(state, config.get("name")),
        current=config.get("show_current", True),
    )
    if (extra := config.get("secondary_info_attribute")) and extra in state.attributes:
        widget.name = home.attribute(state, extra)
    if not config.get("show_forecast", True):
        return widget
    features = int(state.attributes.get("supported_features") or 0)
    supported = [
        kind for bit, kind in ((1, "daily"), (4, "twice_daily"), (2, "hourly")) if features & bit
    ]
    kind = config.get("forecast_type")
    kind = kind if kind in supported else next(iter(supported), None)
    if kind is None:
        return widget
    answer = await home.async_ask("weather", "get_forecasts", state.entity_id, type=kind)
    forecast = (answer.get(state.entity_id) or {}).get("forecast") or []
    times = [dt_util.parse_datetime(str(item.get("datetime"))) for item in forecast]
    dated = [(dt_util.as_local(t), item) for t, item in zip(times, forecast, strict=True) if t]
    if kind == "hourly":
        widget.chart = _hourly_chart(home, state, dated)
        return widget if widget.chart or widget.current else Message(home.label("no_weather"))
    for time, item in dated[: int(config.get("forecast_slots") or 7)]:
        widget.forecast.append(
            Forecast(
                home.day(time.date(), "EEE"),
                item.get("condition"),
                degrees(item.get("temperature")),
                degrees(item["templow"]) if item.get("templow") is not None else "",
                item.get("is_daytime") is False,
            )
        )
    return widget if widget.forecast or widget.current else Message(home.label("no_weather"))


def _hourly_chart(home: Home, state: State, dated: list[tuple[datetime, Config]]) -> Chart | None:
    dated = [(time, item) for time, item in dated if time > home.now - timedelta(hours=1)][:25]
    if len(dated) < 2:
        return None
    inches = state.attributes.get("precipitation_unit") == "in"
    start, end = dated[0][0], dated[-1][0]
    points = [(time.timestamp(), to_number(item.get("temperature"))) for time, item in dated]
    bars = []
    for (time, item), (after, _) in zip(dated, dated[1:], strict=False):
        amount = (to_number(item.get("precipitation")) or 0) * (25.4 if inches else 1)
        if amount > 0:
            snowing = item.get("condition") in ("snowy", "snowy-rainy", "hail")
            bars.append(_wet(home, time.timestamp(), after.timestamp(), amount, snowing))
    return Chart(
        [Series(points)],
        start.timestamp(),
        end.timestamp(),
        home.ticks(start, end),
        home.number,
        "°",
        bars=bars,
        least=110,
    )


def _wet(home: Home, start: float, end: float, mm: float, snowing: bool) -> Bar:
    """An hour of rain or snow. The bar is full at 4 mm."""
    kind = home.label("snow" if snowing else "rain")
    return Bar(start, end, mm / FULL_BAR_MM, kind, snowing)


@card("trmnl-weather")
async def _trmnl_weather(cards: Cards, config: Config) -> Widget:
    """Today's weather from a sensor's attributes. The README has the format."""
    home = cards.home
    state = home.get(config.get("entity"))
    if state is None or state.domain == "weather":
        return await _weather(cards, {**config, "forecast_type": "hourly"})
    data = state.attributes
    updated = data.get("updated")
    if isinstance(updated, str):
        updated = dt_util.parse_datetime(updated)
    fresh = not isinstance(updated, datetime) or (
        home.now - dt_util.as_utc(updated) < timedelta(hours=3)
    )

    def degrees(key: str) -> str:
        value = to_number(data.get(key))
        return f"{home.number(value, 0)}°" if fresh and value is not None else NOTHING

    today = dt_util.start_of_local_day(home.now.date())
    end = dt_util.start_of_local_day(home.now.date() + timedelta(days=1))

    def at(stamp: Any) -> float:
        text = str(stamp)
        moment = dt_util.parse_datetime(text if len(text) > 13 else f"{text}:00")
        if moment is None:
            raise ValueError(f"invalid time {text!r}")
        return (moment if moment.tzinfo else moment.replace(tzinfo=home.now.tzinfo)).timestamp()

    points = [(at(stamp), to_number(value)) for stamp, value in data.get("points") or []]
    inside = [p for p in points if today.timestamp() <= p[0] <= end.timestamp()]
    bars = []
    for stamp, amount, *snow in data.get("precipitation") or []:
        mm = to_number(amount) or 0
        snowing = bool(snow and (to_number(snow[0]) or 0) > 0)
        if mm > 0:
            bars.append(_wet(home, at(stamp), at(stamp) + 3600, mm, snowing))
    condition = home.get(config.get("condition_entity"))
    ticks = home.ticks(today, end)
    return Weather(
        condition.state if condition else data.get("condition"),
        home.hass.states.is_state("sun.sun", "below_horizon"),
        degrees("temperature"),
        degrees("feels_like") if "feels_like" in data else "",
        chart=Chart(
            [Series(inside)] if len(inside) > 1 else [],
            today.timestamp(),
            end.timestamp(),
            ticks,
            home.number,
            "°",
            now=home.now.timestamp(),
            bars=bars if len(inside) > 1 else [],
            empty=home.label("no_weather"),
        ),
    )


# Text


@card("markdown")
async def _markdown(cards: Cards, config: Config) -> Widget | None:
    hass = cards.home.hass
    template = Template(str(config.get("content") or ""), hass)
    variables = {"config": {k: v for k, v in config.items() if k != "_depth"}, "user": ""}
    text = str(template.async_render(variables, parse_result=False))
    blocks = markdown.parse(text)
    title = str(config.get("title") or "")
    if not blocks and not title:
        return None
    return Text(blocks) if config.get("text_only") else Box(Text(blocks), title)


@card("heading")
async def _heading(cards: Cards, config: Config) -> Widget:
    home = cards.home
    badges: list[tuple[str | None, str]] = []
    for item in cards.entity_configs(config, "badges") + cards.entity_configs(config):
        if state := home.get(item.get("entity")):
            icon = home.icon(state, item.get("icon")) if item.get("show_icon", True) else None
            text = cards.content(state, item.get("state_content") or "state")
            badges.append((icon, text if item.get("show_state", True) else ""))
    small = config.get("heading_style") == "subtitle"
    return Heading(str(config.get("heading") or ""), config.get("icon"), small, badges)


@card("clock", "date")
async def _clock(cards: Cards, config: Config) -> Widget:
    home = cards.home
    zone = None
    if name := config.get("time_zone"):
        try:
            zone = await home.hass.async_add_executor_job(ZoneInfo, name)
        except ZoneInfoNotFoundError, ValueError:
            zone = None
    today = home.now.astimezone(zone or home.now.tzinfo).date()
    lines: list[tuple[str, float, bool]] = []
    if title := config.get("title"):
        lines.append((str(title), 16, False))
    style = config.get("date_format")
    if config["type"] == "clock":
        size = {"small": 36, "medium": 56, "large": 80}.get(str(config.get("clock_size")), 48)
        lines.append((home.time(home.now, zone), size, True))
        if style:
            lines.append((home.day(today, _date_style(style)), 18, False))
    else:
        size = {"small": 22, "medium": 28, "large": 40}.get(str(config.get("date_size")), 28)
        lines.append((home.day(today, _date_style(style)), size, True))
    return Centered(lines)


def _date_style(style: Any) -> str:
    if style == "iso":
        return "yyyy-MM-dd"
    return style if style in ("short", "medium", "long", "full") else "full"


# Lists


@card("todo-list", "shopping-list")
async def _todo(cards: Cards, config: Config) -> Widget:
    home = cards.home
    entity = config.get("entity") or "todo.shopping_list"
    state = home.get(entity)
    if state is None:
        return Message(home.label("missing_entity", entity=str(entity)))
    answer = await home.async_ask("todo", "get_items", state.entity_id, status="needs_action")
    rows = []
    for item in (answer.get(state.entity_id) or {}).get("items") or []:
        due = str(item.get("due") or "")
        day, moment = dt_util.parse_date(due), dt_util.parse_datetime(due) if "T" in due else None
        text = home.moment(moment) if moment else home.day(day, "short") if day else ""
        rows.append(Row(str(item.get("summary")), text, "mdi:checkbox-blank-outline"))
    title = str(config.get("title") or home.name(state))
    return Box(_some(rows) if rows else Rows([Row("", icon="mdi:check")]), title)


@card("calendar")
async def _calendar(cards: Cards, config: Config) -> Widget:
    home = cards.home
    ids = [str(item) for item in config.get("entities") or [] if home.get(item)]
    if not ids:
        return Message(home.label("missing_entity", entity="calendar"))
    today = dt_util.start_of_local_day(home.now.date())
    answer = await home.async_ask(
        "calendar",
        "get_events",
        ids,
        start_date_time=home.now.isoformat(),
        end_date_time=(today + timedelta(days=14)).isoformat(),
    )
    events = []
    for found in answer.values():
        for event in (found or {}).get("events") or []:
            text = str(event.get("start"))
            moment = dt_util.parse_datetime(text) if "T" in text else None
            day = dt_util.as_local(moment).date() if moment else dt_util.parse_date(text)
            if day:
                shown = max(day, home.now.date())
                clock = home.time(moment) if moment and day == shown else ""
                order = dt_util.as_utc(moment).timestamp() if clock and moment else 0
                events.append((shown, order, str(event.get("summary") or ""), clock))
    rows: list[Row] = []
    current = None
    for day, _, summary, clock in sorted(events):
        if len(rows) >= MAX_ROWS:
            break
        if day != current:
            rows.append(Row(home.day(day, "full"), kind="section"))
            current = day
        rows.append(Row(summary, clock))
    empty = Rows([Row(home.label("no_events"))])
    return Box(Rows(rows) if rows else empty, str(config.get("title") or ""))


@card("logbook")
async def _logbook(cards: Cards, config: Config) -> Widget:
    home = cards.home
    ids = (config.get("target") or {}).get("entity_id") or config.get("entities") or []
    ids = [ids] if isinstance(ids, str) else [i for i in ids if isinstance(i, str)]
    start = home.now - timedelta(hours=to_number(config.get("hours_to_show")) or 24)
    changes = await home.async_history(ids, start)
    found = []
    for entity_id, points in changes.items():
        state = home.hass.states.get(entity_id)
        previous = points[0][1]
        for time, value in points[1:-1]:
            if value != previous:
                found.append((time, home.name(state), home.translate(state, value)))
            previous = value
    rows = [
        Row(name, value, secondary=home.moment(dt_util.utc_from_timestamp(time)))
        for time, name, value in sorted(found, reverse=True)[:8]
    ]
    empty = Rows([Row(home.label("no_events"))])
    return Box(Rows(rows) if rows else empty, str(config.get("title") or ""))


def _some(rows: list[Row]) -> Rows:
    """A long list, cut with a count of what is missing."""
    if len(rows) <= MAX_ROWS:
        return Rows(rows)
    return Rows([*rows[: MAX_ROWS - 1], Row(f"+{len(rows) - MAX_ROWS + 1}")])


# Containers


@card("vertical-stack")
async def _vertical(cards: Cards, config: Config) -> Widget | None:
    return _titled(config, Stack(found) if (found := await cards.children(config)) else None)


@card("horizontal-stack")
async def _horizontal(cards: Cards, config: Config) -> Widget | None:
    found = await cards.children(config)
    return _titled(config, Beside([(child, 1) for child in found]) if found else None)


@card("grid")
async def _grid(cards: Cards, config: Config) -> Widget | None:
    found = await cards.children(config)
    if not found:
        return None
    columns = max(1, int(config.get("columns") or 3))
    lines = [found[i : i + columns] for i in range(0, len(found), columns)]
    rows: list[Widget] = [Beside([(child, 1) for child in line], columns) for line in lines]
    return _titled(config, Stack(rows))


def _titled(config: Config, widget: Widget | None) -> Widget | None:
    if widget and (title := config.get("title")):
        return Stack([Heading(str(title)), widget])
    return widget


@card("conditional")
async def _conditional(cards: Cards, config: Config) -> Widget | None:
    if not is_visible(cards.home, config.get("conditions")):
        return None
    return await cards.build(config.get("card"), config["_depth"] + 1)


@card("entity-filter")
async def _entity_filter(cards: Cards, config: Config) -> Widget | None:
    kept = []
    for item in cards.entity_configs(config):
        entity = item.get("entity")
        conditions = item.get("conditions") or config.get("conditions")
        states = item.get("state_filter") or config.get("state_filter")
        if conditions:
            matches = is_visible(cards.home, conditions, entity)
        else:
            wanted = [str(s.get("value") if isinstance(s, dict) else s) for s in states or []]
            state = cards.home.actual(entity)
            matches = state is not None and state.state in wanted
        if matches:
            kept.append(item)
    if not kept and config.get("show_empty") is False:
        return None
    nested = {"type": "entities", **(config.get("card") or {}), "entities": kept}
    return await cards.build(nested, config["_depth"] + 1)


# Pictures


@card("picture", "picture-entity", "picture-glance", "picture-elements")
async def _picture(cards: Cards, config: Config) -> Widget:
    home = cards.home
    kind = config["type"]
    state = home.get(config.get("entity"))
    source = config.get("camera_image") or config.get("image_entity") or config.get("image")
    if state and (by_state := (config.get("state_image") or {}).get(state.state)):
        source = by_state
    if source is None and state:
        own = state.domain in ("camera", "image")
        source = state.entity_id if own else state.attributes.get("entity_picture")
    if str(source).startswith("person.") and (person := home.get(source)):
        source = person.attributes.get("entity_picture")
    picture = Picture(await home.async_picture(source), cover=config.get("fit_mode") != "contain")
    if kind == "picture-entity" and state:
        if config.get("show_name", True):
            picture.caption = home.name(state, config.get("name"))
        if config.get("show_state", True):
            picture.value = cards.brief(state)
    elif kind == "picture-glance":
        picture.caption = str(config.get("title") or "")
        shown = [home.get(item.get("entity")) for item in cards.entity_configs(config)]
        picture.value = " · ".join(cards.brief(s) for s in shown[:3] if s)
    elif kind == "picture-elements":
        picture.caption = str(config.get("title") or "")
        picture.cover = False
        picture.labels = _picture_labels(cards, config.get("elements") or [])
    return picture


def _picture_labels(
    cards: Cards, elements: list[Any]
) -> list[tuple[float, float, str | None, str]]:
    home = cards.home
    labels = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        if element.get("type") == "conditional":
            if is_visible(home, element.get("conditions")):
                labels += _picture_labels(cards, element.get("elements") or [])
            continue
        style = element.get("style") or {}
        left, top = (_percent(style.get(side)) for side in ("left", "top"))
        state = home.get(element.get("entity"))
        if left is None or top is None:
            continue
        match element.get("type"):
            case "state-label" | "state-badge" if state:
                name = element.get("attribute")
                text = home.attribute(state, name) if name else home.display(state)
                text = f"{element.get('prefix') or ''}{text}{element.get('suffix') or ''}"
                labels.append((left, top, None, text))
            case "state-icon" if state:
                labels.append((left, top, home.icon(state, element.get("icon")), ""))
            case "icon":
                labels.append((left, top, element.get("icon"), str(element.get("title") or "")))
    return labels


def _percent(value: Any) -> float | None:
    number = to_number(str(value).removesuffix("%")) if str(value).endswith("%") else None
    return None if number is None else number / 100


# Custom cards


def _render(cards: Cards, value: Any) -> str:
    if value is None:
        return ""
    return str(Template(str(value), cards.home.hass).async_render(parse_result=False)).strip()


@card("custom-auto-entities")
async def _auto_entities(cards: Cards, config: Config) -> Widget | None:
    found = auto_entities.find(cards.home, config)
    if not found and config.get("show_empty") is False:
        return None
    nested = config.get("card") or {}
    key = config.get("card_param") or "entities"
    if key == "cards":  # Each entity becomes a card.
        found = [{"type": "tile", **entity} for entity in found]
    return await cards.build({"type": "entities", **nested, key: found}, config["_depth"] + 1)


@card("custom-apexcharts")
async def _apexcharts(cards: Cards, config: Config) -> Widget:
    header = config.get("header") or {}
    span = re.fullmatch(r"(\d+)\s*(h|d|w)\w*", str(config.get("graph_span") or "24h").strip())
    hours = int(span[1]) * {"h": 1, "d": 24, "w": 168}[span[2]] if span else 24
    title = header.get("title") if header.get("show", True) else ""
    entities = config.get("series") or []
    return await _history(cards, {"title": title, "entities": entities, "hours_to_show": hours})


@card("custom-bubble")
async def _bubble(cards: Cards, config: Config) -> Widget | None:
    match config.get("card_type"):
        case "pop-up" | "horizontal-buttons-stack" | "empty-column":
            return None
        case "separator":
            return Heading(str(config.get("name") or ""), config.get("icon"))
    return await cards.custom(config)


@card("custom-title")
async def _custom_title(cards: Cards, config: Config) -> Widget:
    parts: list[Widget] = []
    if title := _render(cards, config.get("title")):
        parts.append(Heading(title))
    if subtitle := _render(cards, config.get("subtitle")):
        parts.append(Text([Block([(subtitle, False)])]))
    return Stack(parts, 2)


@card("custom-template")
async def _custom_template(cards: Cards, config: Config) -> Widget:
    icon = _render(cards, config.get("icon")) or None
    state = cards.home.get(config.get("entity"))
    return Tile(
        _render(cards, config.get("primary")),
        _render(cards, config.get("secondary")),
        icon or cards.home.icon(state),
        cards.home.is_active(state),
        config.get("layout") == "vertical",
    )


@card("custom-chips")
async def _custom_chips(cards: Cards, config: Config) -> Widget | None:
    items = cards.badges([c for c in config.get("chips") or [] if c.get("entity")])
    for chip in config.get("chips") or []:
        if chip.get("type") == "template" and (text := _render(cards, chip.get("content"))):
            items.append((_render(cards, chip.get("icon")) or None, text, False))
    return Badges(items) if items else None


# Views made here


def message_view(home: Home, key: str, **values: str) -> View:
    """A screen that explains why there is nothing else to see."""
    lines: list[tuple[str, float, bool]] = [(home.label(key, **values), 22, True)]
    if (hint := home.label(f"{key}_hint")) != f"{key}_hint":
        lines.append((hint, 17, False))
    return View("panel", [Section([Cell(Centered(lines))])])


def _grid_columns(template: str) -> list[float]:
    """Column weights from a CSS `grid-template-columns`."""
    template = re.sub(
        r"repeat\(\s*(\d+)\s*,\s*([^)]+)\)", lambda m: f"{m[2]} " * min(int(m[1]), 6), template
    )
    weights = []
    for part in template.split():
        number = to_number(re.sub(r"[a-z%]+$", "", part))
        share = number if number and number > 0 else 1.0
        if part.endswith("px"):
            share /= 800
        elif part.endswith("%"):
            share /= 100
        weights.append((share, part.endswith(("px", "%"))))
    fixed = sum(share for share, is_fixed in weights if is_fixed)
    flexible = sum(share for share, is_fixed in weights if not is_fixed) or 1
    rest = max(1 - fixed, 0.1)
    return [share if is_fixed else share / flexible * rest for share, is_fixed in weights] or [1.0]


def _grid_column(layout: Config, areas: list[list[str]], index: int, count: int) -> int:
    """The column a card asks for in `view_layout`, or the next one."""
    if area := layout.get("grid-area"):
        for line in areas:
            if area in line:
                return line.index(area) % count
    if column := to_number(str(layout.get("grid-column") or "").partition("/")[0]):
        return int(max(column, 1) - 1) % count
    return index % count
