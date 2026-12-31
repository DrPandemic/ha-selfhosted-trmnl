"""Entity rules of the popular auto-entities card."""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
import operator
import re
from typing import Any

from homeassistant.core import State
from homeassistant.helpers.template import Template

from .home import Home, to_number

type Config = dict[str, Any]

COMPARISONS = {
    "<=": operator.le,
    ">=": operator.ge,
    "<": operator.lt,
    ">": operator.gt,
}
# Say how to show the entities, not which ones.
NOT_RULES = {"options", "type", "sort"}


def find(home: Home, config: Config) -> list[Config]:
    """The entities the card's filter picks, as an entities card lists them."""
    rules = config.get("filter") or {}
    found: dict[str, Config] = {}
    listed = [*(config.get("entities") or []), *_from_template(home, rules.get("template"))]
    for item in listed:
        entity = {"entity": item} if isinstance(item, str) else item
        if isinstance(entity, dict) and entity.get("entity"):
            found.setdefault(entity["entity"], entity)
    everything = sorted(home.hass.states.async_all(), key=lambda state: state.entity_id)
    for rule in rules.get("include") or []:
        picked = [state for state in everything if _matches(home, rule, state)]
        for state in _sorted(home, picked, rule.get("sort")):
            options = rule.get("options") or {}
            found.setdefault(state.entity_id, {**options, "entity": state.entity_id})
    excluded = rules.get("exclude") or []
    states = [
        home.get(entity_id)
        for entity_id in found
        if (state := home.actual(entity_id)) and not any(_matches(home, r, state) for r in excluded)
    ]
    return [found[state.entity_id] for state in _sorted(home, states, config.get("sort"))]


def _from_template(home: Home, template: Any) -> list[Any]:
    if not template:
        return []
    result = Template(str(template), home.hass).async_render()
    if isinstance(result, str):
        return [part for part in re.split(r"[\s,]+", result) if "." in part]
    return list(result) if isinstance(result, list | tuple) else []


def _matches(home: Home, rule: Any, state: State) -> bool:
    if not isinstance(rule, dict):
        return False
    checks = {key: value for key, value in rule.items() if key not in NOT_RULES}
    return bool(checks) and all(_check(home, key, checks[key], state) for key in checks)


def _check(home: Home, key: str, wanted: Any, state: State) -> bool:
    entry = home.entities.async_get(state.entity_id)
    device = home.devices.async_get(entry.device_id) if entry and entry.device_id else None
    area = home.area_of(state.entity_id)
    match key.partition(" ")[0]:
        case "not":
            return not _matches(home, wanted, state)
        case "or":
            return any(_matches(home, rule, state) for rule in wanted or [])
        case "and":
            return all(_matches(home, rule, state) for rule in wanted or [])
        case "domain":
            return _is(wanted, [state.domain])
        case "entity_id":
            return _is(wanted, [state.entity_id])
        case "state":
            return _is(wanted, [state.state])
        case "name":
            return _is(wanted, [state.name])
        case "group":
            group = home.get(wanted)
            return bool(group) and state.entity_id in group.attributes.get("entity_id", ())
        case "area":
            return bool(area) and _is(wanted, [area.id, area.name])
        case "floor":
            floor = home.floors.async_get_floor(area.floor_id) if area and area.floor_id else None
            return bool(floor) and _is(wanted, [floor.floor_id, floor.name])
        case "device":
            return bool(device) and _is(wanted, [device.id, device.name_by_user, device.name])
        case "integration":
            return bool(entry) and _is(wanted, [entry.platform])
        case "label":
            return bool(entry) and _is(wanted, entry.labels | (device.labels if device else set()))
        case "attributes" if isinstance(wanted, dict):
            return all(_attribute(state, name, value) for name, value in wanted.items())
    return False  # Better too few entities than all of them.


def _attribute(state: State, path: str, wanted: Any) -> bool:
    value: Any = state.attributes
    for part in path.partition(" ")[0].split(":"):
        value = value.get(part) if hasattr(value, "get") else None
    return value is not None and _is(wanted, value if isinstance(value, list) else [value])


def _is(wanted: Any, values: Iterable[Any]) -> bool:
    """Compare as the card does: exact, `*` patterns, /regex/ and numbers."""
    options = wanted if isinstance(wanted, list) else [wanted]
    return any(
        _equals(option, value) for option in options for value in values if value is not None
    )


def _equals(wanted: Any, value: Any) -> bool:
    text, actual = str(wanted).strip(), str(value)
    if isinstance(wanted, bool):
        return actual.lower() in (("true", "on") if wanted else ("false", "off"))
    if len(text) > 2 and text.startswith("/") and text.endswith("/"):
        return re.search(text[1:-1], actual) is not None
    if text.startswith("!"):
        return not _equals(text.lstrip("!= "), value)
    for sign, compare in COMPARISONS.items():
        if text.startswith(sign):
            limit, number = to_number(text[len(sign) :]), to_number(actual)
            return limit is not None and number is not None and compare(number, limit)
    return fnmatchcase(actual, text) if "*" in text else actual == text.removeprefix("==").strip()


def _sorted(home: Home, states: list[State], sort: Any) -> list[State]:
    if not isinstance(sort, dict):
        return states

    def key(state: State) -> tuple[bool, float, str]:
        match sort.get("method"):
            case "name" | "friendly_name":
                value: Any = state.name
            case "state":
                value = state.state
            case "attribute":
                value = state.attributes.get(str(sort.get("attribute")))
            case "last_changed" | "last_updated" as method:
                value = getattr(state, method).timestamp()
            case "area":
                area = home.area_of(state.entity_id)
                value = area.name if area else ""
            case "domain" | "entity_id" as method:
                value = getattr(state, method)
            case _:
                return False, 0, ""
        number = to_number(value)
        as_number = number is not None and (sort.get("numeric") or isinstance(value, float | int))
        return not as_number, number if as_number and number else 0, str(value).lower()

    ordered = sorted(states, key=key, reverse=bool(sort.get("reverse")))
    first = int(sort.get("first") or 0)
    count = sort.get("count")
    return ordered[first : first + int(count)] if count else ordered[first:]
