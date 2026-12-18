"""Tests for Vorwerk config entry setup and runtime data."""
from __future__ import annotations

import asyncio
import logging
import threading
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.loader import async_get_integration
from pybotvac.exceptions import NeatoException, NeatoRobotException
from pybotvac.robot import Robot
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests import Timeout

from custom_components.vorwerk import (
    PLATFORMS,
    VorwerkRobotRuntime,
    VorwerkRobotState,
    VorwerkRuntimeData,
    _async_create_robots,
    _create_vr7_runtimes,
    async_setup,
    async_unload_entry,
)
from custom_components.vorwerk.const import (
    VORWERK_DOMAIN,
    VORWERK_ROBOTS,
    VORWERK_VR7_ID_TOKEN,
    VORWERK_VR7_ROBOTS,
)
from custom_components.vorwerk.coordinator import VorwerkDataUpdateCoordinator


async def test_integration_version_is_logged_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log the manifest version once when the integration is loaded."""
    integration = await async_get_integration(hass, VORWERK_DOMAIN)
    with caplog.at_level(logging.INFO, logger="custom_components.vorwerk"):
        assert await async_setup(hass, {})

    assert caplog.messages.count(
        f"Vorwerk integration version: {integration.version}"
    ) == 1


async def test_config_entry_lifecycle(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup, runtime data, initial refresh, and unloading."""
    config_entry.add_to_hass(hass)
    robot = MagicMock()
    robot.name = "Upstairs"
    robot.serial = "VR300-1234"
    robot.state = {
        "state": 1,
        "details": {"charge": 80, "isDocked": True},
    }
    robot.get_general_info.return_value.json.return_value = {
        "data": {"model": "VR300", "firmware": "4.6.3"}
    }

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=[robot]),
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new=AsyncMock(),
        ) as forward_setups,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    forward_setups.assert_awaited_once_with(config_entry, PLATFORMS)
    assert isinstance(config_entry.runtime_data, VorwerkRuntimeData)
    assert len(config_entry.runtime_data.robots) == 1

    runtime = config_entry.runtime_data.robots[0]
    assert isinstance(runtime, VorwerkRobotRuntime)
    assert runtime.state.robot is robot
    assert runtime.coordinator.data is runtime.state
    assert runtime.coordinator.last_update_success
    assert runtime.state.robot_info == {"model": "VR300", "firmware": "4.6.3"}
    assert config_entry.state is ConfigEntryState.LOADED

    runtime.state.diagnostic_failures.add("get_robot_state")
    previous_failures = runtime.state.diagnostic_failures
    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        assert not await async_unload_entry(hass, config_entry)
    assert runtime.state.diagnostic_failures is previous_failures

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new=AsyncMock(return_value=True),
    ) as unload_platforms:
        assert await hass.config_entries.async_unload(config_entry.entry_id)
    unload_platforms.assert_awaited_once_with(config_entry, PLATFORMS)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert runtime.state.diagnostic_failures is None
    # A worker finishing after unload can only modify its detached set.
    previous_failures.add("get_general_info")
    assert runtime.state.diagnostic_failures is None

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=[robot]),
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.runtime_data.robots[0].state.diagnostic_failures == set()
    assert config_entry.runtime_data.robots[0].state is not runtime.state
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_unload_stops_all_vr7_runtimes(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Stop every Companion connection when the config entry unloads."""
    first = MagicMock()
    first.stop = AsyncMock()
    second = MagicMock()
    second.stop = AsyncMock()
    config_entry.runtime_data = VorwerkRuntimeData(
        robots=[], vr7_robots=[first, second]
    )

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        new=AsyncMock(return_value=True),
    ):
        assert await async_unload_entry(hass, config_entry)

    first.stop.assert_awaited_once_with()
    second.stop.assert_awaited_once_with()


async def test_robot_initialization_failure_is_isolated(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that an unavailable robot is retained for later retries."""
    robot_configs = [
        config_entry.data[VORWERK_ROBOTS][0],
        {
            **config_entry.data[VORWERK_ROBOTS][0],
            "name": "Downstairs",
            "serial": "VR300-5678",
        },
    ]
    response = MagicMock()
    response.json.return_value = {"availableServices": {"houseCleaning": "basic-3"}}

    with patch(
        "pybotvac.robot.Robot.get_robot_state",
        side_effect=[NeatoRobotException("HTTP 404"), response],
    ):
        robots = await _async_create_robots(hass, robot_configs)

    assert [robot.serial for robot in robots] == ["VR300-1234", "VR300-5678"]


async def test_unsupported_robot_is_skipped(
    hass: HomeAssistant, config_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep compatible robots in account order without exposing the skipped serial."""
    config = config_entry.data[VORWERK_ROBOTS][0]
    configs = [
        dict(config, serial=serial) for serial in ("first", "private-serial", "last")
    ]

    def get_state(robot: Robot) -> MagicMock:
        version = "unsupported" if robot.serial == "private-serial" else "basic-3"
        response = MagicMock()
        response.json.return_value = {"availableServices": {"houseCleaning": version}}
        return response

    with patch("pybotvac.robot.Robot.get_robot_state", new=get_state):
        robots = await _async_create_robots(hass, configs)

    assert [robot.serial for robot in robots] == ["first", "last"]
    assert "Skipping unsupported" in caplog.text
    assert "private-serial" not in caplog.text


async def test_only_unsupported_robots_defer_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Do not load a nonempty account with no usable robots."""
    response = MagicMock()
    response.json.return_value = {"availableServices": {}}
    with (
        patch("pybotvac.robot.Robot.get_robot_state", return_value=response),
        pytest.raises(ConfigEntryNotReady),
    ):
        await _async_create_robots(hass, config_entry.data[VORWERK_ROBOTS])


async def test_robot_initialization_timeout_is_isolated(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a request timeout does not abort robot creation."""
    with patch("pybotvac.robot.Robot.get_robot_state", side_effect=Timeout):
        robots = await _async_create_robots(
            hass, config_entry.data[VORWERK_ROBOTS]
        )

    assert len(robots) == 1
    assert robots[0].serial == "VR300-1234"


async def test_account_error_still_defers_config_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a non-robot account error remains config-entry-wide."""
    with (
        patch("pybotvac.robot.Robot.__init__", side_effect=NeatoException("auth")),
        pytest.raises(ConfigEntryNotReady, match="Unable to connect"),
    ):
        await _async_create_robots(hass, config_entry.data[VORWERK_ROBOTS])


async def test_setup_keeps_available_robot_running(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that one failed initial refresh does not block another robot."""
    available = MagicMock(name="available")
    available.name = "Upstairs"
    available.serial = "VR300-1234"
    available.state = {"state": 1, "details": {}}
    available.get_general_info.return_value.json.return_value = {"data": {}}

    unavailable = MagicMock(name="unavailable")
    unavailable.name = "Downstairs"
    unavailable.serial = "VR300-5678"
    type(unavailable).state = PropertyMock(side_effect=NeatoRobotException("HTTP 404"))
    unavailable.get_general_info.side_effect = NeatoRobotException("offline")
    config_entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=[available, unavailable]),
        ),
        patch.object(
            hass.config_entries, "async_forward_entry_setups", new=AsyncMock()
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.LOADED
    first, second = config_entry.runtime_data.robots
    assert first.coordinator.last_update_success
    assert first.state.available
    assert not second.coordinator.last_update_success
    assert not second.state.available


async def test_setup_loads_when_all_legacy_robots_are_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Keep the entry loaded when every saved legacy robot is offline."""
    robots = []
    for serial in ("VR200-1111", "VR300-2222"):
        robot = MagicMock()
        robot.name = "Private robot"
        robot.serial = serial
        type(robot).state = PropertyMock(side_effect=NeatoRobotException("offline"))
        robot.get_general_info.side_effect = NeatoRobotException("offline")
        robots.append(robot)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=robots),
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.LOADED
    assert len(config_entry.runtime_data.robots) == 2
    assert all(
        not runtime.coordinator.last_update_success
        for runtime in config_entry.runtime_data.robots
    )


async def test_mixed_account_starts_vr7_when_legacy_robot_is_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Initialize Companion independently from an unavailable legacy robot."""
    legacy = MagicMock()
    legacy.name = "Legacy"
    legacy.serial = "VR200-1111"
    type(legacy).state = PropertyMock(side_effect=NeatoRobotException("offline"))
    legacy.get_general_info.side_effect = NeatoRobotException("offline")
    vr7 = MagicMock()
    config_entry = MockConfigEntry(
        domain=config_entry.domain,
        unique_id=config_entry.unique_id,
        title=config_entry.title,
        data={
        **config_entry.data,
        VORWERK_VR7_ID_TOKEN: "private-token",
        VORWERK_VR7_ROBOTS: [
            {
                "id": "vr7-id",
                "name": "New robot",
                "serial": "private-serial",
                "model": "VR7",
                "firmware": "1.2.3",
                "vendor": "Vorwerk",
            }
        ],
        },
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=[legacy]),
        ),
        patch("custom_components.vorwerk._create_vr7_runtimes", return_value=[vr7]),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert not config_entry.runtime_data.robots[0].coordinator.last_update_success
    assert config_entry.runtime_data.vr7_robots == [vr7]
    vr7.start.assert_called_once_with()


async def test_create_single_and_multiple_vr7_runtimes(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Create exactly one isolated runtime per configured VR7."""
    robots = [
        {
            "id": robot_id,
            "name": robot_id,
            "serial": "",
            "model": "VR7",
            "firmware": "",
            "vendor": "Vorwerk",
        }
        for robot_id in ("first", "second")
    ]
    entry = MockConfigEntry(
        domain=config_entry.domain,
        data={
            **config_entry.data,
            VORWERK_VR7_ID_TOKEN: "private-token",
            VORWERK_VR7_ROBOTS: robots,
        },
    )

    runtimes = _create_vr7_runtimes(hass, entry)

    assert [runtime.unique_id for runtime in runtimes] == ["vr7_first", "vr7_second"]
    legacy_entry = MockConfigEntry(domain=config_entry.domain, data=config_entry.data)
    assert _create_vr7_runtimes(hass, legacy_entry) == []


async def test_slow_robot_does_not_block_other_update(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that per-robot coordinator refreshes execute concurrently."""
    slow_robot = MagicMock()
    slow_robot.serial = "slow"
    slow_state = VorwerkRobotState(slow_robot)
    fast_robot = MagicMock()
    fast_robot.serial = "fast"
    fast_state = VorwerkRobotState(fast_robot)
    slow = VorwerkDataUpdateCoordinator(hass, config_entry, slow_state)
    fast = VorwerkDataUpdateCoordinator(hass, config_entry, fast_state)
    release = asyncio.Event()
    fast_finished = asyncio.Event()

    async def slow_update() -> VorwerkRobotState:
        await release.wait()
        return slow_state

    async def fast_update() -> VorwerkRobotState:
        fast_finished.set()
        return fast_state

    with (
        patch.object(slow, "_async_update_data", side_effect=slow_update),
        patch.object(fast, "_async_update_data", side_effect=fast_update),
    ):
        refreshes = asyncio.gather(slow.async_refresh(), fast.async_refresh())
        await fast_finished.wait()
        assert not refreshes.done()
        assert fast.last_update_success
        release.set()
        await refreshes


def test_device_info(robot: MagicMock) -> None:
    """Test stable device information."""
    from custom_components.vorwerk import VorwerkRobotState

    robot_state = VorwerkRobotState(robot)
    robot_state.robot_info = {"model": "VR300", "firmware": "4.6.3"}

    assert robot_state.device_info == {
        "identifiers": {("vorwerk", "VR300-1234")},
        "manufacturer": "Vorwerk",
        "model": "VR300",
        "name": "Upstairs",
        "sw_version": "4.6.3",
    }


async def test_reload_does_not_overlap_an_unfinished_robot_update(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A replacement coordinator waits for its robot's previous worker."""
    config_entry.add_to_hass(hass)
    old_robot = MagicMock(name="old_robot")
    new_robot = MagicMock(name="new_robot")
    old_robot.serial = new_robot.serial = "VR300-1234"
    release = threading.Event()
    same_robot_starts = threading.Event()
    future = None

    def update(state: VorwerkRobotState) -> None:
        if state.robot is old_robot:
            release.wait(timeout=5)
        if state.robot is new_robot:
            same_robot_starts.set()

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(side_effect=[[old_robot], [new_robot]]),
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
        patch.object(hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=True)),
        patch.object(VorwerkRobotState, "update", update),
        patch("custom_components.vorwerk.coordinator.ROBOT_API_TIMEOUT", 0.05),
    ):
        try:
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            old = config_entry.runtime_data.robots[0].coordinator
            assert not old.last_update_success
            future = old._update_future
            assert future is not None and not future.done()
            assert await hass.config_entries.async_unload(config_entry.entry_id)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            replacement = config_entry.runtime_data.robots[0].coordinator
            assert replacement is not old
            assert not same_robot_starts.is_set()
            assert not replacement.last_update_success
        finally:
            release.set()
            if future is not None:
                await asyncio.wait_for(asyncio.shield(future), timeout=2)
        await replacement.async_refresh()
        assert replacement.last_update_success
        assert same_robot_starts.is_set()
        assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_reload_defers_real_robot_constructor_status_request(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Do not send a real constructor's status request over a pending poll."""
    config_entry.add_to_hass(hass)
    release = threading.Event()
    poll_started = threading.Event()
    state_requests = 0
    future = None

    def post(*_args, **kwargs):
        nonlocal state_requests
        response = MagicMock()
        command = kwargs["json"]["cmd"]
        if command == "getRobotState":
            state_requests += 1
            if state_requests == 2:
                poll_started.set()
                assert release.wait(timeout=5)
            response.json.return_value = {
                "result": "ok",
                "state": 1,
                "availableServices": {"houseCleaning": "basic-4"},
            }
        else:
            assert command == "getGeneralInfo"
            response.json.return_value = {"result": "ok", "data": {"model": "VR300"}}
        return response

    with (
        patch("pybotvac.robot.requests.post", side_effect=post),
        patch.object(hass.config_entries, "async_forward_entry_setups", new=AsyncMock()),
        patch.object(hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=True)),
        patch("custom_components.vorwerk.coordinator.ROBOT_API_TIMEOUT", 0.2),
    ):
        try:
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            previous = config_entry.runtime_data.robots[0]
            assert poll_started.is_set()
            future = previous.coordinator._update_future
            assert future is not None and not future.done()
            assert state_requests == 2

            assert await hass.config_entries.async_unload(config_entry.entry_id)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            replacement = config_entry.runtime_data.robots[0]
            assert isinstance(replacement.state.robot, Robot)
            assert replacement.state.robot is not previous.state.robot
            assert state_requests == 2
            assert replacement.state.compatibility_pending
        finally:
            release.set()
            if future is not None:
                await asyncio.wait_for(asyncio.shield(future), timeout=2)

        await replacement.coordinator.async_refresh()
        assert replacement.coordinator.last_update_success
        assert not replacement.state.compatibility_pending
        assert state_requests == 3
        assert await hass.config_entries.async_unload(config_entry.entry_id)
