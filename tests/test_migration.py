"""Tests for Vorwerk entity registry migrations."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vorwerk import (
    _async_migrate_schedule_switch_entities,
    _async_reset_entity_display_names,
)


def create_entry(
    registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    domain: str,
    unique_id: str,
    *,
    name: str | None = None,
) -> er.RegistryEntry:
    """Create an entity registry entry."""
    entry = registry.async_get_or_create(
        domain,
        "vorwerk",
        unique_id,
        config_entry=config_entry,
        suggested_object_id="upstairs",
    )
    if name is not None:
        entry = registry.async_update_entity(entry.entity_id, name=name)
    return entry


async def test_migrate_legacy_schedule_unique_id(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
) -> None:
    """Migrate only the legacy unique ID, preserving the existing entity ID."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy = create_entry(
        registry,
        config_entry,
        "switch",
        "VR300-1234",
        name="Upstairs Schedule",
    )

    await _async_migrate_schedule_switch_entities(
        hass, config_entry, [robot]
    )
    await _async_reset_entity_display_names(hass, config_entry, [robot])

    migrated = registry.async_get(legacy.entity_id)
    assert migrated is not None
    assert migrated.unique_id == "VR300-1234_schedule"
    assert migrated.name is None
    assert migrated.id == legacy.id


async def test_current_schedule_entry_is_preserved(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
) -> None:
    """Test that an existing current schedule entry remains the same entry."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    current = create_entry(
        registry,
        config_entry,
        "switch",
        "VR300-1234_schedule",
        name="My timetable",
    )

    await _async_migrate_schedule_switch_entities(hass, config_entry, [robot])

    preserved = registry.async_get(current.entity_id)
    assert preserved is not None
    assert preserved.id == current.id
    assert preserved.unique_id == "VR300-1234_schedule"
    assert preserved.name == "My timetable"


@pytest.mark.parametrize("unique_id", ["VR300-1234", "VR300-1234_schedule"])
@pytest.mark.parametrize("case", ["custom", "registered", "state_only"])
async def test_preserve_schedule_id_during_migration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
    unique_id: str,
    case: str,
) -> None:
    """Keep custom IDs and avoid renaming into another entity's ID on reload."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    entry = create_entry(registry, config_entry, "switch", unique_id)
    if case == "registered":
        other = registry.async_get_or_create(
            "switch", "other", "unrelated", suggested_object_id="upstairs_schedule"
        )
    elif case == "state_only":
        hass.states.async_set("switch.upstairs_schedule", "on")
    else:
        entry = registry.async_update_entity(
            entry.entity_id, new_entity_id="switch.my_cleaning_timer"
        )

    for _ in range(2):
        await _async_migrate_schedule_switch_entities(hass, config_entry, [robot])
        preserved = registry.async_get(entry.entity_id)
        assert preserved is not None
        assert preserved.id == entry.id
        assert preserved.unique_id == "VR300-1234_schedule"
        if case == "registered":
            assert registry.async_get(other.entity_id) == other
        elif case == "state_only":
            assert hass.states.is_state("switch.upstairs_schedule", "on")


@pytest.mark.parametrize(
    "case", ["default", "custom_id", "custom_settings", "disabled"]
)
async def test_custom_legacy_schedule_with_current_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
    case: str,
) -> None:
    """Only the current switch survives a duplicate and responds after reload."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy = create_entry(registry, config_entry, "switch", robot.serial)
    legacy = registry.async_update_entity(
        legacy.entity_id, new_entity_id="switch.clean_after_lunch"
    )
    current = create_entry(registry, config_entry, "switch", f"{robot.serial}_schedule")
    current_id = "switch.my_timer" if case == "custom_id" else "switch.upstairs_schedule"
    current = registry.async_update_entity(current.entity_id, new_entity_id=current_id)
    if case == "custom_settings":
        current = registry.async_update_entity(
            current_id, name="Weekday timer", area_id="custom-area"
        )
    if case == "disabled":
        current = registry.async_update_entity(
            current.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )

    robot.state = {"state": 1, "details": {"charge": 80, "isDocked": True}}
    robot.get_general_info.return_value.json.return_value = {
        "data": {"model": "VR300", "firmware": "4.6.3"}
    }
    with patch(
        "custom_components.vorwerk._async_create_robots",
        new=AsyncMock(return_value=[robot]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

        assert registry.async_get(legacy.entity_id) is None
        assert hass.states.get(legacy.entity_id) is None
        if current.disabled:
            assert hass.states.get(current_id) is None
        else:
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": current_id}, blocking=True
            )
            robot.enable_schedule.assert_called_once_with()
            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": current_id}, blocking=True
            )
            robot.disable_schedule.assert_called_once_with()

        switches = {
            item.entity_id: item.id
            for item in er.async_entries_for_config_entry(registry, config_entry.entry_id)
            if item.domain == "switch"
        }
        assert switches == {current_id: current.id}
        assert registry.async_get(current_id).disabled_by == current.disabled_by
        assert registry.async_get(current_id).name == current.name
        assert registry.async_get(current_id).area_id == current.area_id
        assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_legacy_duplicate_is_removed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
) -> None:
    """Test removal of a true legacy duplicate in favor of the current entry."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy = create_entry(registry, config_entry, "switch", "VR300-1234")
    current = create_entry(
        registry,
        config_entry,
        "switch",
        "VR300-1234_schedule",
    )

    await _async_migrate_schedule_switch_entities(hass, config_entry, [robot])

    assert registry.async_get(legacy.entity_id) is None
    assert registry.async_get_entity_id(
        "switch", "vorwerk", "VR300-1234_schedule"
    ) is not None
    assert registry.async_get(current.entity_id).id == current.id


async def test_reset_only_legacy_display_names(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
) -> None:
    """Test legacy name reset while preserving user-defined names."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    schedule = create_entry(
        registry,
        config_entry,
        "switch",
        "VR300-1234_schedule",
        name="Upstairs Zeitplan",
    )
    battery = create_entry(
        registry,
        config_entry,
        "sensor",
        "VR300-1234_battery",
        name="Upstairs Battery",
    )
    custom = create_entry(
        registry,
        config_entry,
        "sensor",
        "VR300-1234_custom",
        name="Keep this name",
    )

    await _async_reset_entity_display_names(hass, config_entry, [robot])

    assert registry.async_get(schedule.entity_id).name is None
    assert registry.async_get(battery.entity_id).name is None
    assert registry.async_get(custom.entity_id).name == "Keep this name"


async def test_custom_schedule_and_battery_names_are_preserved(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    robot: MagicMock,
) -> None:
    """Test protection of user-defined entity names."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    schedule = create_entry(
        registry,
        config_entry,
        "switch",
        "VR300-1234_schedule",
        name="Weekday plan",
    )
    battery = create_entry(
        registry,
        config_entry,
        "sensor",
        "VR300-1234_battery",
        name="Charge upstairs",
    )

    await _async_reset_entity_display_names(hass, config_entry, [robot])

    assert registry.async_get(schedule.entity_id).name == "Weekday plan"
    assert registry.async_get(battery.entity_id).name == "Charge upstairs"
