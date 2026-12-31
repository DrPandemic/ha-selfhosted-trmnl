"""Reads Home Assistant the way its frontend does: names, values, icons, history."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
import io
import math
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from babel import Locale, UnknownLocaleError
from babel.dates import format_date, format_datetime, format_time
from babel.numbers import format_decimal
from PIL import Image, ImageOps

from homeassistant.components.sensor import async_rounded_state
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.icon import async_get_icons
from homeassistant.helpers.translation import (
    async_translate_state,
    async_translate_state_attr,
)
from homeassistant.util import dt as dt_util

from .messages import Messages

if TYPE_CHECKING:
    from .readings import Readings

NOTHING = "–"
MAX_PICTURE_BYTES = 10_000_000
SPACE_BEFORE_PERCENT = {"cs", "de", "fi", "fr", "sk", "sv"}
NUMBER_DOMAINS = {"counter", "input_number", "number"}
TIMESTAMP_DOMAINS = {"button", "event", "input_button", "scene", "stt", "tts", "notify"}

# States that count as off, besides "off". From the frontend's state_active.ts.
INACTIVE = {
    "alarm_control_panel": {"disarmed"},
    "alert": {"idle"},
    "climate": {"idle"},
    "cover": {"closed"},
    "device_tracker": {"not_home"},
    "lawn_mower": {"docked", "paused", "idle"},
    "lock": {"locked"},
    "media_player": {"standby", "idle"},
    "person": {"not_home"},
    "vacuum": {"idle", "docked", "paused"},
    "valve": {"closed"},
    "timer": {"idle", "paused"},
}
# Always lit in the frontend. On 4 grays, that would only be noise.
NEVER_ACTIVE = {
    "sensor",
    "number",
    "input_number",
    "input_text",
    "text",
    "select",
    "input_select",
    "weather",
    "sun",
    "zone",
    "counter",
    "input_datetime",
    "date",
    "time",
    "datetime",
    "scene",
    "script",
    "button",
    "input_button",
    "event",
}
PERCENT_ATTRIBUTES = {
    "battery_level",
    "current_humidity",
    "current_position",
    "humidity",
    "percentage",
}
TEMPERATURE_ATTRIBUTES = {
    "current_temperature", "temperature", "target_temp_high", "target_temp_low",
    "apparent_temperature", "dew_point", "templow", "min_temp", "max_temp",
}  # fmt: skip


# From the frontend, for entities whose integration has no icons of its own.
FALLBACK_ICONS = {
    "alert": "alert", "automation": "robot", "calendar": "calendar", "climate": "thermostat",
    "counter": "counter", "date": "calendar", "datetime": "calendar-clock",
    "device_tracker": "account", "group": "google-circles-communities", "image": "image",
    "input_boolean": "toggle-switch", "input_button": "button-pointer",
    "input_datetime": "calendar-clock", "input_number": "ray-vertex",
    "input_select": "format-list-bulleted", "input_text": "form-textbox",
    "lawn_mower": "robot-mower", "light": "lightbulb", "number": "ray-vertex",
    "person": "account", "plant": "flower", "proximity": "apple-safari", "remote": "remote",
    "scene": "palette", "schedule": "calendar-clock", "script": "script-text",
    "select": "format-list-bulleted", "sensor": "eye", "siren": "bullhorn", "text": "form-textbox",
    "time": "clock", "timer": "timer-outline", "todo": "clipboard-list", "vacuum": "robot-vacuum",
    "weather": "weather-partly-cloudy", "zone": "map-marker-radius",
}  # fmt: skip


# The date formats to choose from. Others follow the language and country.
DATE_FORMATS = {"month_day": "MM/dd", "day_month": "dd/MM", "year_month_day": "yyyy-MM-dd"}


class Home:
    """One drawing's view of Home Assistant."""

    def __init__(
        self,
        hass: HomeAssistant,
        messages: Messages,
        date_format: str | None = None,
        readings: Readings | None = None,
    ) -> None:
        self.hass = hass
        self.label = messages
        self._readings = readings
        self.date_format = DATE_FORMATS.get(date_format or "")
        self.now = dt_util.now()
        self.language = hass.config.language
        self.locale = Locale("en")
        self.entities = er.async_get(hass)
        self.devices = dr.async_get(hass)
        self.areas = ar.async_get(hass)
        self.floors = fr.async_get(hass)
        self._icons: dict[str, Any] = {}
        self._component_icons: dict[str, Any] = {}

    async def async_prepare(self) -> None:
        """Load what the rest of the class then uses without waiting."""
        self.locale = await self.hass.async_add_executor_job(
            _load_locale, self.language, self.hass.config.country
        )
        self._component_icons = await async_get_icons(self.hass, "entity_component")
        self._icons = await async_get_icons(self.hass, "entity")

    # Numbers and dates

    def number(self, value: float, decimals: int) -> str:
        pattern = "#,##0" + ("." + "0" * decimals if decimals else "")
        text = format_decimal(value, pattern, locale=self.locale)
        if text.startswith("-") and not any(c in "123456789" for c in text):
            text = text[1:]
        return text.replace("-", "−")

    def with_unit(self, text: str, unit: str | None) -> str:
        if not unit:
            return text
        if unit == "°" or (unit == "%" and self.locale.language not in SPACE_BEFORE_PERCENT):
            return f"{text}{unit}"
        return f"{text} {unit}"

    def time(self, moment: datetime, zone: Any = None) -> str:
        local = moment.astimezone(zone or self.now.tzinfo)
        return format_time(local.time(), "short", locale=self.locale)

    def day(self, moment: date, style: str = "medium") -> str:
        return format_date(moment, style, locale=self.locale)

    def moment(self, moment: datetime) -> str:
        """A time today, or a date and time."""
        local = moment.astimezone(self.now.tzinfo)
        if local.date() == self.now.date():
            return self.time(moment)
        style = self.date_format or ("MMM d" if self._month_first else "d MMM")
        day = self.day(local.date(), style)
        return f"{day} {self.time(moment)}"

    def stamp(self) -> str:
        """When the screen was drawn."""
        if self.date_format:
            return f"{self.day(self.now.date(), self.date_format)} {self.time(self.now)}"
        return format_datetime(self.now.replace(tzinfo=None), "short", locale=self.locale)

    @property
    def _month_first(self) -> bool:
        pattern = self.date_format or self.locale.date_formats["short"].pattern
        return pattern.lower().find("m") < pattern.lower().find("d")

    # Entities

    def actual(self, entity_id: Any) -> State | None:
        """The state as it is, for conditions and filters."""
        return self.hass.states.get(entity_id) if isinstance(entity_id, str) else None

    def get(self, entity_id: Any) -> State | None:
        """The state to draw, which can be a sensor's last reading."""
        state = self.actual(entity_id)
        return self._readings.latest(state) if state and self._readings else state

    def name(self, state: State | None, configured: Any = None, fallback: str = "") -> str:
        """The configured name, which can be text or parts such as the area."""
        if isinstance(configured, str):
            return configured
        if state is None:
            return fallback
        if configured:
            parts = configured if isinstance(configured, list) else [configured]
            names = [self._name_part(state, part) for part in parts if isinstance(part, dict)]
            if joined := " ".join(name for name in names if name):
                return joined
        return state.name

    def _name_part(self, state: State, part: dict[str, Any]) -> str | None:
        entry = self.entities.async_get(state.entity_id)
        device = self.devices.async_get(entry.device_id) if entry and entry.device_id else None
        match part.get("type"):
            case "text":
                return part.get("text")
            case "device":
                return device and (device.name_by_user or device.name)
            case "entity":
                own = entry and (entry.name or entry.original_name)
                return own or (device and (device.name_by_user or device.name)) or state.name
            case "area" | "floor" as kind:
                area = self.area_of(state.entity_id)
                if kind == "area" or area is None:
                    return area and area.name
                floor = self.floors.async_get_floor(area.floor_id) if area.floor_id else None
                return floor and floor.name
        return None

    def area_of(self, entity_id: str) -> ar.AreaEntry | None:
        entry = self.entities.async_get(entity_id)
        area_id = entry and entry.area_id
        if entry and not area_id and entry.device_id:
            device = self.devices.async_get(entry.device_id)
            area_id = device and device.area_id
        return self.areas.async_get_area(area_id) if area_id else None

    def is_active(self, state: State | None) -> bool:
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "off"):
            return False
        if state.domain in NEVER_ACTIVE:
            return False
        if state.domain == "plant":
            return state.state == "problem"
        if state.domain == "group":
            return state.state in ("on", "home", "open", "unlocked", "problem")
        return state.state not in INACTIVE.get(state.domain, ())

    def is_numeric(self, state: State) -> bool:
        return (
            "unit_of_measurement" in state.attributes
            or "state_class" in state.attributes
            or state.domain in NUMBER_DOMAINS
        ) and to_number(state.state) is not None

    def value(self, state: State | None) -> tuple[str, str]:
        """The state as (text, unit)."""
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return NOTHING, ""
        if self.is_numeric(state):
            raw = state.state
            if state.domain == "sensor":
                raw = async_rounded_state(self.hass, state.entity_id, state)
                decimals = len(raw.partition(".")[2]) if raw != state.state else None
            else:
                decimals = None
            if decimals is None:
                decimals = min(len(raw.partition(".")[2]), 2) if "e" not in raw.lower() else 2
            unit = state.attributes.get("unit_of_measurement") or ""
            return self.number(float(raw), decimals), str(unit)
        return self._text(state), ""

    def _text(self, state: State) -> str:
        device_class = state.attributes.get("device_class")
        if state.domain in TIMESTAMP_DOMAINS or device_class in ("timestamp", "uptime"):
            moment = dt_util.parse_datetime(state.state)
            return self.moment(dt_util.as_utc(moment)) if moment else state.state
        if device_class == "date" or state.domain in ("date", "time", "datetime", "input_datetime"):
            if (moment := dt_util.parse_datetime(state.state)) and " " in state.state.strip():
                return self.moment(dt_util.as_utc(moment))
            if day := dt_util.parse_date(state.state):
                return self.day(day)
            if clock := dt_util.parse_time(state.state):
                return format_time(clock, "short", locale=self.locale)
            return state.state
        return self.translate(state, state.state)

    def translate(self, state: State, value: str) -> str:
        entry = self.entities.async_get(state.entity_id)
        return async_translate_state(
            self.hass,
            value,
            state.domain,
            entry and entry.platform,
            entry and entry.translation_key,
            state.attributes.get("device_class"),
        )

    def display(self, state: State | None) -> str:
        return self.with_unit(*self.value(state))

    def attribute(self, state: State, name: str) -> str:
        """An attribute, formatted. Empty if the entity doesn't have it."""
        value = state.attributes.get(name)
        if value is None or value == "":
            return ""
        if isinstance(value, bool):
            return str(value).lower()
        if isinstance(value, datetime):
            return self.moment(dt_util.as_utc(value))
        if name == "brightness" and (level := to_number(value)) is not None:
            return self.with_unit(self.number(max(1, level / 255 * 100), 0), "%")
        if isinstance(value, int | float):
            decimals = 0 if float(value).is_integer() else 1
            unit = ""
            if name in PERCENT_ATTRIBUTES:
                unit = "%"
            elif name in TEMPERATURE_ATTRIBUTES:
                unit = state.attributes.get("temperature_unit") or self.temperature_unit
            else:
                unit = state.attributes.get(f"{name}_unit") or ""
            return self.with_unit(self.number(value, decimals), unit)
        if isinstance(value, list | tuple | set):
            return ", ".join(str(item) for item in value)
        text = str(value)
        if len(text) >= 16 and (moment := dt_util.parse_datetime(text)):
            return self.moment(dt_util.as_utc(moment))
        entry = self.entities.async_get(state.entity_id)
        return async_translate_state_attr(
            self.hass,
            text,
            state.domain,
            entry and entry.platform,
            entry and entry.translation_key,
            state.attributes.get("device_class"),
            name,
        )

    @property
    def temperature_unit(self) -> str:
        return self.hass.config.units.temperature_unit

    def icon(self, state: State | None, configured: Any = None) -> str:
        """The configured icon, or the one the frontend would pick."""
        if isinstance(configured, str) and configured.startswith("mdi:"):
            return configured
        if state is None:
            return "mdi:help-circle-outline"
        if (own := state.attributes.get("icon")) and str(own).startswith("mdi:"):
            return own
        entry = self.entities.async_get(state.entity_id)
        if entry and entry.translation_key:
            by_key = self._icons.get(entry.platform, {}).get(state.domain, {})
            if icon := _pick_icon(by_key.get(entry.translation_key), state.state):
                return icon
        by_class = self._component_icons.get(state.domain, {})
        for key in (state.attributes.get("device_class"), "_"):
            if key and (icon := _pick_icon(by_class.get(key), state.state)):
                return icon
        if state.domain == "sun":
            up = state.state == "above_horizon"
            return "mdi:white-balance-sunny" if up else "mdi:weather-night"
        return f"mdi:{FALLBACK_ICONS.get(state.domain, 'bookmark-outline')}"

    # Data that takes time to get

    async def async_history(
        self, entity_ids: Iterable[str], start: datetime
    ) -> dict[str, list[tuple[float, str]]]:
        """(timestamp, state) changes since `start`, up to now."""
        ids = [entity_id for entity_id in entity_ids if self.get(entity_id)]
        if not ids or "recorder" not in self.hass.config.components:
            return {}
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        found = await get_instance(self.hass).async_add_executor_job(
            lambda: history.get_significant_states(
                self.hass,
                dt_util.as_utc(start),
                None,
                ids,
                significant_changes_only=False,
                no_attributes=True,
            )
        )
        first, last = start.timestamp(), self.now.timestamp()
        changes = {}
        for entity_id, states in found.items():
            points = [(max(s.last_updated.timestamp(), first), s.state) for s in states]
            if points:
                changes[entity_id] = [*points, (last, points[-1][1])]
        return changes

    async def async_statistics(
        self, ids: set[str], start: datetime, end: datetime | None, period: str
    ) -> dict[str, list[dict[str, Any]]]:
        if "recorder" not in self.hass.config.components:
            return {}
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
            statistics_during_period,
        )

        return await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            dt_util.as_utc(start),
            end and dt_util.as_utc(end),
            ids,
            period,
            None,
            {"change", "max", "mean", "min", "state", "sum"},
        )

    async def async_ask(
        self, domain: str, action: str, entity_id: str | list[str], **data: Any
    ) -> dict[str, Any]:
        """Call an action that answers with data, by entity."""
        answer = await self.hass.services.async_call(
            domain, action, {"entity_id": entity_id, **data}, blocking=True, return_response=True
        )
        return answer or {}

    async def async_picture(self, source: Any) -> Image.Image:
        """A picture from an entity, HA's own storage or the web."""
        if isinstance(source, dict):
            source = source.get("media_content_id")
        if not isinstance(source, str) or not source:
            raise HomeAssistantError("no picture")
        content = await self._async_picture_bytes(source)
        return await self.hass.async_add_executor_job(_open_picture, content)

    async def _async_picture_bytes(self, source: str) -> bytes | Path:
        if match := re.match(r"/api/(?:camera|image)_proxy(?:_stream)?/([a-z_]+\.\w+)", source):
            source = match[1]
        if source.startswith("camera."):
            from homeassistant.components.camera import (  # noqa: PLC0415
                async_get_image as async_get_camera_image,
            )

            return (await async_get_camera_image(self.hass, source)).content
        if source.startswith("image."):
            from homeassistant.components.image import async_get_image  # noqa: PLC0415

            return (await async_get_image(self.hass, source)).content
        if source.startswith("/local/"):
            return _inside(Path(self.hass.config.path("www")), source[7:].partition("?")[0])
        if match := re.match(r"(?:/api/image/serve/|media-source://image_upload/)(\w+)", source):
            return _inside(Path(self.hass.config.path("image")), f"{match[1]}/original")
        if source.startswith(("http://", "https://")):
            session = async_get_clientsession(self.hass)
            async with session.get(source) as answer:
                answer.raise_for_status()
                body = bytearray()
                async for chunk in answer.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_PICTURE_BYTES:
                        raise HomeAssistantError("the picture is too large")
                return bytes(body)
        raise HomeAssistantError(f"unsupported picture source {source}")

    def ticks(self, start: datetime, end: datetime) -> list[tuple[float, str]]:
        """Round times for a chart's axis."""
        hours = (end - start).total_seconds() / 3600
        ticks = []
        if hours > 60:
            every = max(1, math.ceil(hours / 24 / 8))
            day = start.astimezone(self.now.tzinfo).date() + timedelta(days=1)
            while (moment := dt_util.start_of_local_day(day)) <= end:
                style = "EEE" if hours <= 24 * 8 else "d/M" if not self._month_first else "M/d"
                ticks.append((moment.timestamp(), self.day(day, style)))
                day += timedelta(days=every)
            return ticks
        every = next((n for n in (1, 2, 3, 4, 6, 12) if hours / n <= 8), 12)
        moment = dt_util.start_of_local_day(start.astimezone(self.now.tzinfo).date())
        while moment <= end:
            local = moment.astimezone(self.now.tzinfo)
            if moment >= start and local.hour % every == 0:
                ticks.append((moment.timestamp(), self.time(moment)))
            moment = dt_util.as_utc(moment) + timedelta(hours=1)
        return ticks


def to_number(value: Any) -> float | None:
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _load_locale(language: str, country: str | None) -> Locale:
    """The closest locale. Runs in a thread, because Babel reads files."""
    tag = language.replace("-", "_")
    locale = Locale("en")
    for candidate in (f"{tag}_{country}" if country and "_" not in tag else "", tag, tag[:2]):
        if not candidate:
            continue
        try:
            locale = Locale.parse(candidate)
            break
        except UnknownLocaleError, ValueError:
            continue
    # Loads everything that is used later, so the event loop never waits for a file.
    moment = datetime(2026, 1, 2, 3, 4)
    format_datetime(moment, "short", locale=locale)
    format_date(moment, "EEE d MMM", locale=locale)
    format_time(moment.time(), "short", locale=locale)
    format_decimal(1.5, locale=locale)
    return locale


def _pick_icon(icons: Any, state: str) -> str | None:
    if not isinstance(icons, dict):
        return None
    if icon := icons.get("state", {}).get(state):
        return icon
    if (ranges := icons.get("range")) and (value := to_number(state)) is not None:
        below = [key for key in ranges if float(key) <= value]
        if below:
            return ranges[max(below, key=float)]
    return icons.get("default")


def _inside(folder: Path, name: str) -> Path:
    path = (folder / name).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise HomeAssistantError("picture outside of its folder")
    return path


def _open_picture(content: bytes | Path) -> Image.Image:
    source = content if isinstance(content, Path) else io.BytesIO(content)
    with Image.open(source) as image:
        image.draft("L", (1600, 1600))
        turned = ImageOps.exif_transpose(image).convert("RGBA")
    turned.thumbnail((1600, 1600))
    paper = Image.new("RGBA", turned.size, "white")
    return Image.alpha_composite(paper, turned).convert("L")
