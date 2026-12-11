"""Regression tests for privacy at Home Assistant error boundaries."""
from __future__ import annotations

import logging
import traceback
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed
from pybotvac.exceptions import NeatoRobotException
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests import HTTPError, RequestException, Timeout

from custom_components.vorwerk import VorwerkRobotState, _async_create_robots
from custom_components.vorwerk.coordinator import VorwerkDataUpdateCoordinator
from custom_components.vorwerk.diagnostics import robot_log_id
from custom_components.vorwerk.vacuum import VorwerkVacuumEntity


@pytest.mark.parametrize(
    ("operation", "error_type"),
    [
        ("poll", NeatoRobotException),
        ("poll", RequestException),
        ("command", NeatoRobotException),
        ("command", RuntimeError),
        ("boundaries", NeatoRobotException),
        ("boundaries", RuntimeError),
    ],
)
async def test_error_logs_and_tracebacks_omit_private_contents(
    hass: HomeAssistant, config_entry: MockConfigEntry,
    robot: MagicMock, caplog: pytest.LogCaptureFixture,
    operation: str, error_type: type[Exception],
) -> None:
    """Keep logs pseudonymous and payload-free while UI errors name the robot."""
    robot.name = "Private owner@example.invalid"
    robot.serial = "PRIVATE-SERIAL-1234"
    private = "secret-private token-private response-private https://private.invalid"
    error = error_type(private)
    error.__cause__ = HTTPError(private, response=MagicMock(status_code=503))
    state = VorwerkRobotState(robot)
    coordinator = VorwerkDataUpdateCoordinator(
        hass, config_entry=config_entry, robot_state=state
    )
    coordinator.async_request_refresh = AsyncMock()
    entity = VorwerkVacuumEntity(coordinator)
    entity.hass = hass

    if operation == "poll":
        def update() -> None:
            raise error

        state.update = update
        invoke = coordinator._async_update_data
    elif operation == "command":
        robot.start_cleaning.side_effect = error
        invoke = entity.async_start
    else:
        robot.get_map_boundaries.side_effect = error
        invoke = entity._async_ensure_boundaries_loaded

    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk"),
        pytest.raises((HomeAssistantError, UpdateFailed)) as raised,
    ):
        await invoke()

    rendered = caplog.text + "".join(traceback.format_exception(raised.value))
    assert error_type.__name__ in rendered
    assert "HTTP status 503" in rendered
    assert robot_log_id(robot) in rendered
    assert robot.name not in caplog.text
    if operation != "poll":
        assert raised.value.translation_placeholders["robot"] == robot.name
    for value in [robot.serial, *private.split()]:
        assert value not in rendered
    assert robot.serial not in coordinator.name
    coordinator.async_request_refresh.assert_not_awaited()


async def test_coordinator_logs_sanitized_failure_and_recovers(
    hass: HomeAssistant, config_entry: MockConfigEntry,
    robot: MagicMock, caplog: pytest.LogCaptureFixture,
) -> None:
    """Check HA's actual refresh logger, including repeated errors and recovery."""
    state = VorwerkRobotState(robot)
    coordinator = VorwerkDataUpdateCoordinator(
        hass, config_entry=config_entry, robot_state=state
    )
    error = NeatoRobotException("private-response private-secret")
    outcomes = iter([error, error, None])

    def update() -> None:
        if (failure := next(outcomes)) is not None:
            raise failure

    with (
        caplog.at_level(logging.DEBUG),
        patch.object(state, "update", new=update),
    ):
        await coordinator.async_refresh()
        assert not coordinator.last_update_success
        await coordinator.async_refresh()
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert "private-response" not in caplog.text
    assert "private-secret" not in caplog.text
    assert robot.name not in caplog.text
    assert robot.serial not in caplog.text


@pytest.mark.parametrize("error_type", [NeatoRobotException, Timeout])
async def test_robot_initialization_errors_are_sanitized(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    error_type: type[Exception],
) -> None:
    """Keep isolated constructor failures out of integration logs."""
    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk"),
        patch(
            "pybotvac.robot.Robot.get_robot_state",
            side_effect=error_type("private-endpoint private-secret"),
        ),
    ):
        robots = await _async_create_robots(hass, config_entry.data["robots"])

    assert len(robots) == 1
    assert error_type.__name__ in caplog.text
    assert robot_log_id(robots[0]) in caplog.text
    assert "private-endpoint" not in caplog.text
    assert "private-secret" not in caplog.text
