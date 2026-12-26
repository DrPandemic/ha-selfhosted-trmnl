"""What the device reported at its last check-in."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricPotential,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import TrmnlEntity
from .server import TrmnlConfigEntry, TrmnlServer
from .store import CheckIn


@dataclass(frozen=True, kw_only=True)
class TrmnlSensorDescription(SensorEntityDescription):
    value: Callable[[CheckIn], datetime | float | str | None]


SENSORS = (
    TrmnlSensorDescription(
        key="battery_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda check_in: check_in.battery,
    ),
    TrmnlSensorDescription(
        key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda check_in: check_in.signal,
    ),
    TrmnlSensorDescription(
        key="last_check_in",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda check_in: check_in.at,
    ),
    TrmnlSensorDescription(
        key="next_check_in",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda check_in: check_in.next,
    ),
    TrmnlSensorDescription(
        key="firmware",
        value=lambda check_in: check_in.firmware,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: TrmnlConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    server = entry.runtime_data
    async_add_entities(TrmnlSensor(server, description) for description in SENSORS)


class TrmnlSensor(TrmnlEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    entity_description: TrmnlSensorDescription

    def __init__(self, server: TrmnlServer, description: TrmnlSensorDescription) -> None:
        super().__init__(server, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> datetime | float | str | None:
        check_in = self.server.store.check_in
        return self.entity_description.value(check_in) if check_in else None
