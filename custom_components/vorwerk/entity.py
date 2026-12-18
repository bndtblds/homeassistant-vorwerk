"""Shared entity helpers for Vorwerk."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from time import monotonic
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from pybotvac.exceptions import NeatoRobotException
from requests import Response

from .const import ROBOT_API_TIMEOUT, VORWERK_DOMAIN
from .coordinator import VorwerkDataUpdateCoordinator
from .diagnostics import call_pybotvac, exception_summary, robot_log_id
from .log import get_logger

_LOGGER = get_logger(__name__)


class VorwerkEntity(CoordinatorEntity[VorwerkDataUpdateCoordinator]):
    """Base entity for Vorwerk platforms."""

    def __init__(self, coordinator: VorwerkDataUpdateCoordinator) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)
        self.robot_state = coordinator.robot_state
        self.robot = self.robot_state.robot

    @property
    def available(self) -> bool:
        """Return whether the entity is available."""
        return super().available and self.robot_state.available

    @property
    def device_info(self):
        """Return device information for the robot."""
        return self.robot_state.device_info

    async def _async_call_robot_command(
        self,
        command: Callable[..., Any],
        *args: Any,
        refresh: bool = True,
    ) -> None:
        """Run a blocking robot command and optionally refresh the coordinator."""
        operation = getattr(command, "__name__", type(command).__name__)
        robot_id = robot_log_id(self.robot)
        if self.robot_state.compatibility_pending:
            _LOGGER.warning(
                "Blocked Vorwerk command %s for %s pending compatibility check",
                operation,
                robot_id,
            )
            raise HomeAssistantError(
                translation_domain=VORWERK_DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"robot": self.robot.name},
            )

        started_at = monotonic()
        _LOGGER.debug("Starting Vorwerk command %s for %s", operation, robot_id)
        try:
            response = await asyncio.wait_for(
                self.hass.async_add_executor_job(call_pybotvac, command, *args),
                timeout=ROBOT_API_TIMEOUT,
            )
            # pybotvac accepts non-ok results and may retry before returning.
            if isinstance(response, Response) and response.json()["result"] != "ok":
                raise NeatoRobotException("Robot rejected command")
        except TimeoutError:
            _LOGGER.error("Vorwerk command %s timed out for %s", operation, robot_id)
            _LOGGER.debug(
                "Vorwerk command %s timed out for %s after %.1f seconds",
                operation,
                robot_id,
                monotonic() - started_at,
            )
            raise HomeAssistantError(
                translation_domain=VORWERK_DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"robot": self.robot.name},
            ) from None
        except Exception as err:  # noqa: BLE001 - Keep backend contents out of HA logs.
            _LOGGER.error(
                "Vorwerk command %s failed for %s (%s)",
                operation,
                robot_id,
                exception_summary(err),
            )
            _LOGGER.debug(
                "Vorwerk command %s failed for %s after %.1f seconds (%s)",
                operation,
                robot_id,
                monotonic() - started_at,
                exception_summary(err),
            )
            raise HomeAssistantError(
                translation_domain=VORWERK_DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"robot": self.robot.name},
            ) from None
        _LOGGER.debug(
            "Finished Vorwerk command %s for %s in %.1f seconds",
            operation,
            robot_id,
            monotonic() - started_at,
        )
        if refresh:
            await self.coordinator.async_request_refresh()
