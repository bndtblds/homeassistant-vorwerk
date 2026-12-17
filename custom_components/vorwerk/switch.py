"""Switch platform for Vorwerk robots."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import VorwerkConfigEntry
from .const import VORWERK_DOMAIN
from .entity import VorwerkEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VorwerkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Vorwerk switches."""
    registered = {
        item.unique_id
        for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if item.domain == "switch" and item.platform == VORWERK_DOMAIN
    }
    switches = []
    for runtime in entry.runtime_data.robots:
        serial = runtime.state.robot.serial
        switches.append(VorwerkScheduleSwitch(runtime.coordinator))
        # Only reuse an existing pair. Never create a legacy ID for a new robot.
        if serial in registered and f"{serial}_schedule" in registered:
            switches.append(VorwerkScheduleSwitch(runtime.coordinator, legacy=True))
    async_add_entities(switches)


class VorwerkScheduleSwitch(VorwerkEntity, SwitchEntity):
    """Expose the robot schedule as a switch."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_translation_key = "schedule"

    def __init__(self, coordinator, *, legacy: bool = False) -> None:
        """Initialize the schedule switch."""
        super().__init__(coordinator)
        serial = self.robot.serial
        self._attr_unique_id = serial if legacy else f"{serial}_schedule"

    @property
    def is_on(self) -> bool:
        """Return whether the schedule is enabled."""
        return bool(self.robot_state.schedule_enabled)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the cleaning schedule."""
        await self._async_call_robot_command(self.robot.enable_schedule)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the cleaning schedule."""
        await self._async_call_robot_command(self.robot.disable_schedule)
