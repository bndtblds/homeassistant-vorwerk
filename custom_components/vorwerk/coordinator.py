"""Data update coordinator for Vorwerk robots."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from pybotvac.exceptions import NeatoException
from requests import RequestException

from .const import MIN_TIME_BETWEEN_UPDATES, ROBOT_API_TIMEOUT
from .diagnostics import exception_summary, robot_log_id
from .log import get_logger

if TYPE_CHECKING:
    from . import VorwerkRobotState

_LOGGER = get_logger(__name__)
_DATA_UPDATE_FUTURES = "vorwerk_robot_update_futures"


def robot_job_futures(hass: HomeAssistant) -> dict[str, asyncio.Future[Any]]:
    """Share status-related executor jobs across config entry reloads."""
    return hass.data.setdefault(_DATA_UPDATE_FUTURES, {})


def clear_robot_job(
    jobs: dict[str, asyncio.Future[Any]],
    serial: str,
    future: asyncio.Future[Any],
) -> None:
    """Remove the finished job without removing a newer one."""
    if jobs.get(serial) is future:
        jobs.pop(serial, None)
    if not future.cancelled():
        future.exception()


class VorwerkDataUpdateCoordinator(DataUpdateCoordinator["VorwerkRobotState"]):
    """Coordinate updates for a single Vorwerk robot."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        robot_state: VorwerkRobotState,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            name=f"vorwerk_{robot_log_id(robot_state.robot)}",
            update_interval=MIN_TIME_BETWEEN_UPDATES,
            config_entry=config_entry,
        )
        self.robot_state = robot_state
        self._serial = robot_state.robot.serial
        self._update_futures = robot_job_futures(hass)

    @property
    def _update_future(self) -> asyncio.Future[None] | None:
        """Return the outstanding update for this robot."""
        return self._update_futures.get(self._serial)

    @_update_future.setter
    def _update_future(self, future: asyncio.Future[None] | None) -> None:
        if future is None:
            self._update_futures.pop(self._serial, None)
        else:
            self._update_futures[self._serial] = future

    async def _async_update_data(self) -> VorwerkRobotState:
        """Fetch the latest robot data."""
        previous = self._update_future
        if previous is not None and not previous.done():
            raise UpdateFailed(
                f"Previous update for Vorwerk {robot_log_id(self.robot_state.robot)} "
                "is still running"
            )

        update_future = self.hass.async_add_executor_job(self.robot_state.update)
        self._update_future = update_future
        update_future.add_done_callback(self._async_clear_update_future)

        try:
            done, _ = await asyncio.wait(
                (update_future,),
                timeout=ROBOT_API_TIMEOUT,
            )
            if not done:
                raise TimeoutError
            await update_future
        except TimeoutError:
            raise UpdateFailed(
                f"Timed out updating Vorwerk {robot_log_id(self.robot_state.robot)}"
            ) from None
        except (NeatoException, RequestException) as err:
            raise UpdateFailed(
                f"Error communicating with Vorwerk {robot_log_id(self.robot_state.robot)} "
                f"({exception_summary(err)})"
            ) from None
        return self.robot_state

    def _async_clear_update_future(self, future: asyncio.Future[None]) -> None:
        """Clear finished update jobs and consume delayed executor exceptions."""
        clear_robot_job(self._update_futures, self._serial, future)
