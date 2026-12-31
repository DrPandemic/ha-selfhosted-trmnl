"""Last readings of sensors, shown while a sensor is briefly unavailable."""

from __future__ import annotations

from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State, StateMachine

from .home import to_number

MAX_MISSES = 10


class Readings:
    """The last number of each sensor drawn, and how many check-ins in a row lacked one."""

    def __init__(self, saved: dict[str, dict[str, Any]] | None = None) -> None:
        self._kept = {
            entity_id: (str(reading["value"]), int(reading["misses"]))
            for entity_id, reading in (saved or {}).items()
        }

    def as_dict(self) -> dict[str, dict[str, Any]]:
        return {
            entity_id: {"value": value, "misses": misses}
            for entity_id, (value, misses) in self._kept.items()
        }

    def latest(self, state: State) -> State:
        """The state, or the sensor's last reading if it has none now."""
        if state.domain != "sensor":
            return state
        if to_number(state.state) is not None:
            self._kept[state.entity_id] = (state.state, 0)
            return state
        kept = self._kept.get(state.entity_id)
        if kept is None or state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return state
        return State(
            state.entity_id,
            kept[0],
            state.attributes,
            last_changed=state.last_changed,
            last_reported=state.last_reported,
            last_updated=state.last_updated,
        )

    def check_in(self, states: StateMachine) -> None:
        """Count the sensors without a reading, and forget those that missed too many."""
        for entity_id, (value, misses) in list(self._kept.items()):
            state = states.get(entity_id)
            if state and to_number(state.state) is not None:
                self._kept[entity_id] = (state.state, 0)
            elif misses + 1 < MAX_MISSES:
                self._kept[entity_id] = (value, misses + 1)
            else:
                del self._kept[entity_id]
