"""Whether a card is visible, by the frontend's rules.

A panel is not a browser: nobody is logged in, and the window is 800 pixels
wide. Conditions that are unknown here leave the card visible.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.exceptions import TemplateError
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util

from .home import Home, to_number

SCREEN_WIDTH = 800
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def is_visible(home: Home, conditions: Any, host: str | None = None) -> bool:
    """All conditions must hold. `host` is the card's own entity."""
    if not conditions:
        return True
    items = conditions if isinstance(conditions, list) else [conditions]
    return all(_check(home, item, host) for item in items if isinstance(item, dict))


def _check(home: Home, condition: dict[str, Any], host: str | None) -> bool:
    nested = condition.get("conditions") or []
    nested = nested if isinstance(nested, list) else [nested]
    match condition.get("condition", "state"):
        case "state":
            return _state(home, condition, host)
        case "numeric_state":
            return _numeric(home, condition, host)
        case "and":
            return all(_check(home, item, host) for item in nested)
        case "or":
            return not nested or any(_check(home, item, host) for item in nested)
        case "not":
            return not any(_check(home, item, host) for item in nested)
        case "screen":
            return _screen(str(condition.get("media_query") or ""))
        case "time":
            return _time(home, condition)
        case "user" | "location":
            return False
        case "template":
            return _template(home, condition)
    return True


def _entity(condition: dict[str, Any], host: str | None) -> str | None:
    entity = condition.get("entity_id") or condition.get("entity") or host
    return entity[0] if isinstance(entity, list) and entity else entity


def _state(home: Home, condition: dict[str, Any], host: str | None) -> bool:
    state = home.actual(_entity(condition, host))
    if state is None:
        actual = "unknown"
    elif attribute := condition.get("attribute"):
        value = state.attributes.get(attribute)
        actual = "unknown" if value is None else str(value)
    else:
        actual = state.state
    wanted = condition.get("state", condition.get("state_not"))
    if wanted is None:
        return False
    values = [str(value) for value in (wanted if isinstance(wanted, list) else [wanted])]
    values += [other.state for value in values if (other := home.actual(value))]
    return (actual in values) == ("state" in condition)


def _numeric(home: Home, condition: dict[str, Any], host: str | None) -> bool:
    state = home.actual(_entity(condition, host))
    if state is None:
        return False
    attribute = condition.get("attribute")
    value = to_number(state.attributes.get(attribute) if attribute else state.state)
    if value is None:
        return False

    def limit(key: str) -> float | None:
        raw = condition.get(key)
        other = home.actual(raw)
        return to_number(other.state if other else raw)

    above, below = limit("above"), limit("below")
    return (above is None or value > above) and (below is None or value < below)


def _screen(query: str) -> bool:
    def matches(part: str) -> bool:
        least = [float(n) for n in re.findall(r"min-width:\s*([\d.]+)px", part)]
        most = [float(n) for n in re.findall(r"max-width:\s*([\d.]+)px", part)]
        return all(n <= SCREEN_WIDTH for n in least) and all(n >= SCREEN_WIDTH for n in most)

    return not query or any(matches(part) for part in query.split(","))


def _time(home: Home, condition: dict[str, Any]) -> bool:
    days = condition.get("weekdays")
    if days and WEEKDAYS[home.now.weekday()] not in days:
        return False
    now = home.now.time()
    after = dt_util.parse_time(str(condition.get("after") or ""))
    before = dt_util.parse_time(str(condition.get("before") or ""))
    if after and before and after > before:
        return now >= after or now < before
    return (after is None or now >= after) and (before is None or now < before)


def _template(home: Home, condition: dict[str, Any]) -> bool:
    try:
        text = Template(str(condition.get("value_template", "")), home.hass).async_render(
            parse_result=False
        )
    except TemplateError:
        return False
    return str(text).strip().lower() in ("true", "yes", "on", "1", "enable")
