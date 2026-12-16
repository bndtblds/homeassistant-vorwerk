"""End-to-end regression tests for robot construction and recovery."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pybotvac.robot import Robot
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests import Response, Timeout

from custom_components.vorwerk import VorwerkRobotState, _async_create_robots
from custom_components.vorwerk.const import VORWERK_ROBOTS
from custom_components.vorwerk.coordinator import VorwerkDataUpdateCoordinator
from custom_components.vorwerk.vacuum import VorwerkVacuumEntity


def api_response(payload: dict, status: int = 200) -> Response:
    """Return a real requests response with simulated API data."""
    response = Response()
    response.status_code = status
    response.url = "https://example.invalid/robot"
    response._content = json.dumps(payload).encode()
    return response


def robot_state_payload(service_version: str | None = "basic-3") -> dict:
    """Return a valid pybotvac robot-state response."""
    available_services = {}
    if service_version is not None:
        available_services["houseCleaning"] = service_version
    return {
        "version": 1,
        "reqId": "1",
        "result": "ok",
        "data": {},
        "state": 1,
        "details": {"charge": 80, "isDocked": True},
        "availableServices": available_services,
    }


def general_info_response() -> Response:
    """Return a valid general-info response."""
    return api_response(
        {
            "version": 1,
            "reqId": "1",
            "result": "ok",
            "data": {"model": "VR300", "firmware": "test"},
        }
    )


@pytest.mark.parametrize(
    "constructor_failure",
    [api_response({}, status=404), Timeout("constructor timeout")],
)
async def test_real_robot_recovers_and_accepts_command(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    constructor_failure: Response | Timeout,
) -> None:
    """Recover a real Robot after constructor failure and run a command."""
    responses = [
        constructor_failure,
        general_info_response(),
        api_response(robot_state_payload()),
        api_response(robot_state_payload()),
        api_response(robot_state_payload()),
        api_response(robot_state_payload()),
        api_response(robot_state_payload()),
    ]

    with patch("pybotvac.robot.requests.post", side_effect=responses) as post:
        robots = await _async_create_robots(hass, config_entry.data[VORWERK_ROBOTS])
        robot = robots[0]
        assert type(robot) is Robot

        robot_state = VorwerkRobotState(robot)
        coordinator = VorwerkDataUpdateCoordinator(
            hass, config_entry=config_entry, robot_state=robot_state
        )
        entity = VorwerkVacuumEntity(coordinator)
        entity.hass = hass
        assert not entity.available
        with pytest.raises(HomeAssistantError):
            await entity._async_call_robot_command(
                robot.start_cleaning, refresh=False
            )
        assert post.call_count == 1

        await coordinator.async_refresh()

        assert coordinator.last_update_success
        assert robot_state.available
        assert entity.available

        await entity._async_call_robot_command(robot.start_cleaning, refresh=False)

    commands = [call.kwargs["json"]["cmd"] for call in post.call_args_list]
    assert commands == [
        "getRobotState",
        "getGeneralInfo",
        "getRobotState",
        "getRobotState",
        "getRobotState",
        "getRobotState",
        "startCleaning",
    ]


@pytest.mark.parametrize(
    ("command", "result"),
    [("pause_cleaning", "command_rejected"), ("enable_schedule", "ko")],
)
async def test_rejected_command_raises_service_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    command: str,
    result: str,
) -> None:
    """A schema-valid rejection must not be reported as a completed command."""
    payload = robot_state_payload()
    payload["result"] = result
    payload["data"] = {"message": "private-response"}
    responses = [api_response(robot_state_payload()), api_response(payload)]
    with patch("pybotvac.robot.requests.post", side_effect=responses) as post:
        (robot,) = await _async_create_robots(hass, config_entry.data[VORWERK_ROBOTS])
        coordinator = VorwerkDataUpdateCoordinator(
            hass, config_entry=config_entry, robot_state=VorwerkRobotState(robot)
        )
        entity = VorwerkVacuumEntity(coordinator)
        entity.hass = hass
        with (
            patch.object(coordinator, "async_request_refresh") as refresh,
            pytest.raises(HomeAssistantError) as error,
        ):
            await entity._async_call_robot_command(getattr(robot, command))

    assert error.value.translation_key == "command_failed"
    assert post.call_count == 2
    refresh.assert_not_called()
    assert "Finished Vorwerk command" not in caplog.text
    assert "private-response" not in caplog.text


@pytest.mark.parametrize("service_version", [None, "unsupported-1"])
async def test_real_robot_recovery_rejects_unsupported_service(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    service_version: str | None,
) -> None:
    """Keep a recovered robot unavailable until compatibility is confirmed."""
    responses = [
        api_response({}, status=404),
        general_info_response(),
        api_response(robot_state_payload(service_version)),
    ]

    with patch("pybotvac.robot.requests.post", side_effect=responses):
        robot = (
            await _async_create_robots(hass, config_entry.data[VORWERK_ROBOTS])
        )[0]
        assert type(robot) is Robot

        robot_state = VorwerkRobotState(robot)
        coordinator = VorwerkDataUpdateCoordinator(
            hass, config_entry=config_entry, robot_state=robot_state
        )

        healthy_robot = MagicMock()
        healthy_robot.name = "Healthy"
        healthy_robot.serial = "VR300-HEALTHY"
        healthy_robot.state = robot_state_payload()
        healthy_robot.get_general_info.return_value = general_info_response()
        healthy_state = VorwerkRobotState(healthy_robot)
        healthy_coordinator = VorwerkDataUpdateCoordinator(
            hass, config_entry=config_entry, robot_state=healthy_state
        )

        await asyncio.gather(
            coordinator.async_refresh(), healthy_coordinator.async_refresh()
        )

    assert not coordinator.last_update_success
    assert not robot_state.available
    assert healthy_coordinator.last_update_success
    assert healthy_state.available
