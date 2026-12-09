"""Tests for Vorwerk blocking-call diagnostics."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pybotvac.exceptions import NeatoRobotException

from custom_components.vorwerk import VorwerkRobotState
from custom_components.vorwerk.diagnostics import (
    http_status_from_exception,
    robot_log_id,
    timed_cloud_call,
    timed_robot_call,
)


def test_robot_log_id_masks_serial(robot: MagicMock) -> None:
    """Test that diagnostics never expose the complete robot serial."""
    assert robot_log_id(robot).startswith("robot-")
    assert robot_log_id(robot) == robot_log_id(
        SimpleNamespace(name="Another name", serial=robot.serial)
    )
    assert robot.name not in robot_log_id(robot)
    assert "VR300-1234" not in robot_log_id(robot)


def test_timed_robot_call_logs_timing_only_at_debug(
    caplog: pytest.LogCaptureFixture,
    robot: MagicMock,
) -> None:
    """Test successful blocking-call timing diagnostics."""
    logger = logging.getLogger("test.vorwerk.diagnostics")
    failures: set[str] = set()
    call = MagicMock(return_value="result")

    with (
        caplog.at_level(logging.DEBUG, logger=logger.name),
        patch(
            "custom_components.vorwerk.diagnostics.monotonic",
            side_effect=[10.0, 12.5],
        ),
    ):
        assert timed_robot_call(logger, robot, "get_robot_state", call, failures=failures) == "result"

    timing_records = [
        record for record in caplog.records if "2.5 seconds" in record.message
    ]
    assert len(timing_records) == 1
    assert timing_records[0].levelno == logging.DEBUG
    assert "VR300-1234" not in caplog.text


def test_repeated_robot_failures_warn_once_until_success(
    caplog: pytest.LogCaptureFixture,
    robot: MagicMock,
) -> None:
    """Test that repeated polling failures do not flood warning logs."""
    logger = logging.getLogger("test.vorwerk.repeated_diagnostics")
    failures: set[str] = set()
    call = MagicMock(
        side_effect=[
            RuntimeError("offline"),
            RuntimeError("offline"),
            None,
            RuntimeError("offline"),
        ]
    )

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        with pytest.raises(RuntimeError, match="offline"):
            timed_robot_call(logger, robot, "get_robot_state", call, failures=failures)
        with pytest.raises(RuntimeError, match="offline"):
            timed_robot_call(logger, robot, "get_robot_state", call, failures=failures)
        timed_robot_call(logger, robot, "get_robot_state", call, failures=failures)
        with pytest.raises(RuntimeError, match="offline"):
            timed_robot_call(logger, robot, "get_robot_state", call, failures=failures)

    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and "get_robot_state" in record.message
    ]
    assert len(warnings) == 2


def test_failure_warning_omits_timing_and_sensitive_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test safe HTTP failure metadata without arguments or response content."""
    logger = logging.getLogger("test.vorwerk.auth_diagnostics")
    response = MagicMock(status_code=403)
    error = RuntimeError("secret response body")
    error.response = response
    call = MagicMock(side_effect=error)

    with (
        caplog.at_level(logging.DEBUG, logger=logger.name),
        patch(
            "custom_components.vorwerk.diagnostics.monotonic",
            side_effect=[30.0, 31.5],
        ),
        pytest.raises(RuntimeError, match="secret response body"),
    ):
        timed_cloud_call(
            logger,
            "OTP token exchange",
            call,
            "owner@example.com",
            "123456",
        )

    warning = next(record for record in caplog.records if record.levelno == logging.WARNING)
    assert "HTTP status 403" in warning.message
    assert "seconds" not in warning.message
    assert any(
        record.levelno == logging.DEBUG and "1.5 seconds" in record.message
        for record in caplog.records
    )
    assert "owner@example.com" not in caplog.text
    assert "123456" not in caplog.text
    assert "secret response body" not in caplog.text


@pytest.mark.parametrize("second_serial", ["VR200-1234", "VR300-1234"])
def test_warning_suppression_is_owned_by_each_robot(
    caplog: pytest.LogCaptureFixture, second_serial: str
) -> None:
    """Names, serial suffixes, and even duplicate devices cannot share state."""
    logger = logging.getLogger("test.vorwerk.independent")
    states = [
        VorwerkRobotState(SimpleNamespace(name="Private name", serial=serial))
        for serial in ("VR300-1234", second_serial)
    ]
    failure = MagicMock(side_effect=RuntimeError("private response"))
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        for state in states:
            for _ in range(2):
                with pytest.raises(RuntimeError):
                    timed_robot_call(
                        logger, state.robot, "get_robot_state", failure,
                        failures=state.diagnostic_failures,
                    )
        timed_robot_call(
            logger, states[0].robot, "get_robot_state", lambda: None,
            failures=states[0].diagnostic_failures,
        )
        assert states[0].diagnostic_failures == set()
        assert states[1].diagnostic_failures == {"get_robot_state"}
        with pytest.raises(RuntimeError):
            timed_robot_call(
                logger, states[0].robot, "get_general_info", failure,
                failures=states[0].diagnostic_failures,
            )
    assert sum(record.levelno == logging.WARNING for record in caplog.records) == 3
    for private in ("Private name", "VR300-1234", "VR200-1234", "private response"):
        assert private not in caplog.text


def test_http_status_handles_exception_cycles() -> None:
    """Exception metadata traversal terminates even for a cyclic cause chain."""
    error = RuntimeError("private")
    error.__cause__ = error
    assert http_status_from_exception(error) is None


def test_polling_suppresses_warnings_independently_until_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Exercise the actual polling call sites for two colliding display names."""
    states = []
    for serial in ("FIRST-1234", "SECOND-1234"):
        robot = MagicMock()
        robot.name = "Private name"
        robot.serial = serial
        robot.state = {"state": 1}
        robot.get_general_info.side_effect = NeatoRobotException("private payload")
        states.append(VorwerkRobotState(robot))

    with caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk"):
        for state in states:
            state.update()
            state.update()
        states[0].robot.get_general_info.side_effect = None
        states[0].robot.get_general_info.return_value.json.return_value = {
            "data": {"model": "VR200"}
        }
        states[0].update()
        states[1].update()

    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert states[0].diagnostic_failures == set()
    assert states[1].diagnostic_failures == {"get_general_info"}
    assert "private payload" not in caplog.text
    assert "Private name" not in caplog.text
    assert "FIRST-1234" not in caplog.text
    assert "SECOND-1234" not in caplog.text
