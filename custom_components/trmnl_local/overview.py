"""An overview for dashboards that have no cards of their own.

Home Assistant generates its default dashboard in the browser, so there is
nothing to read. This builds a similar one, sized for a small screen: the
weather, who is home, and a section per area.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import State

from .home import Home

MAX_PER_AREA = 4
MAX_WITHOUT_AREAS = 12

# What says most about a room, first. None matches any device class.
INTERESTING: tuple[tuple[str, frozenset[str] | None], ...] = (
    ("climate", None),
    ("sensor", frozenset({"temperature"})),
    ("sensor", frozenset({"humidity"})),
    ("alarm_control_panel", None),
    ("lock", None),
    ("cover", None),
    ("binary_sensor", frozenset({"door", "window", "garage_door", "opening"})),
    ("binary_sensor", frozenset({"moisture", "smoke", "gas", "carbon_monoxide"})),
    ("light", None),
    ("sensor", frozenset({"moisture", "carbon_dioxide", "pm25", "aqi", "illuminance"})),
    ("sensor", frozenset({"power", "energy"})),
    ("media_player", None),
    ("fan", None),
    ("humidifier", None),
    ("vacuum", None),
    ("switch", None),
    ("binary_sensor", frozenset({"motion", "occupancy", "presence"})),
)


def generate(home: Home) -> dict[str, Any]:
    """A view config, as if someone had made this dashboard by hand."""
    states = [state for state in home.hass.states.async_all() if _is_primary(home, state)]
    states.sort(key=lambda state: state.entity_id)
    sections: list[dict[str, Any]] = []

    if weather := next((s for s in states if s.domain == "weather"), None):
        card = {"type": "weather-forecast", "entity": weather.entity_id}
        sections.append({"cards": [card]})

    by_area: dict[str, list[State]] = {}
    for state in states:
        if area := home.area_of(state.entity_id):
            by_area.setdefault(area.id, []).append(state)
    areas = [area for area in home.areas.async_list_areas() if area.id in by_area]
    for area in sorted(areas, key=lambda area: area.name.casefold()):
        if picked := _pick(by_area[area.id], MAX_PER_AREA):
            heading = {"type": "heading", "heading": area.name, "icon": area.icon}
            sections.append({"cards": [heading, *map(_tile, picked)]})

    if len(sections) <= 1 and (picked := _pick(states, MAX_WITHOUT_AREAS)):
        sections.append({"cards": [_tile(state) for state in picked]})

    people = [state.entity_id for state in states if state.domain == "person"]
    return {
        "type": "sections",
        "badges": [{"type": "entity", "entity": person, "show_name": True} for person in people],
        "sections": sections,
    }


def _tile(state: State) -> dict[str, Any]:
    return {"type": "tile", "entity": state.entity_id}


def _is_primary(home: Home, state: State) -> bool:
    """Leave out what is hidden or only there for diagnostics and setup."""
    entry = home.entities.async_get(state.entity_id)
    if entry is None:
        return state.state != "unavailable"
    return not (entry.hidden_by or entry.entity_category) and state.state != "unavailable"


def _pick(states: list[State], most: int) -> list[State]:
    """The most telling entities, at most two of a kind."""
    picked: list[State] = []
    for domain, classes in INTERESTING:
        matching = [
            state
            for state in states
            if state.domain == domain
            and (classes is None or state.attributes.get("device_class") in classes)
        ]
        picked += matching[: 2 if classes is None else 1]
        if len(picked) >= most:
            break
    return picked[:most]
