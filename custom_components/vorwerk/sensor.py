"""Sensor platform for Vorwerk robots."""
from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import VorwerkConfigEntry
from .entity import VorwerkEntity
from .vr7 import VorwerkVr7Runtime

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VorwerkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Vorwerk sensors."""
    async_add_entities(
        [
            VorwerkBatterySensor(robot_runtime.coordinator)
            for robot_runtime in entry.runtime_data.robots
        ]
        + [VorwerkVr7BatterySensor(runtime) for runtime in entry.runtime_data.vr7_robots]
    )


class VorwerkVr7BatterySensor(SensorEntity):
    """VR7 battery level received through Companion."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "battery"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, runtime: VorwerkVr7Runtime) -> None:
        """Initialize the VR7 battery sensor."""
        self._runtime = runtime
        self._attr_unique_id = f"{runtime.unique_id}_battery"
        self._attr_device_info = runtime.device_info
        self._remove_listener = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to this robot's battery state only."""
        self._remove_listener = self._runtime.async_add_listener(
            self.async_write_ha_state
        )

    async def async_will_remove_from_hass(self) -> None:
        """Remove the runtime listener."""
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None

    @property
    def available(self) -> bool:
        """Return whether this robot has a live Companion state."""
        return self._runtime.state.available

    @property
    def native_value(self) -> int | None:
        """Return the VR7 battery percentage."""
        return self._runtime.state.battery_level


class VorwerkBatterySensor(VorwerkEntity, SensorEntity):
    """Battery level sensor for a Vorwerk robot."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_has_entity_name = True
    _attr_translation_key = "battery"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator) -> None:
        """Initialize the battery sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{self.robot.serial}_battery"

    @property
    def native_value(self) -> int | None:
        """Return battery level as a percentage."""
        return self.robot_state.battery_level
