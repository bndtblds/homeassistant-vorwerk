"""The Vorwerk Kobold integration."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import voluptuous as vol
from homeassistant.components.vacuum import DOMAIN as VACUUM_DOMAIN
from homeassistant.components.vacuum import VacuumActivity, VacuumEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.typing import ConfigType
from pybotvac.exceptions import (
    NeatoException,
    NeatoRobotException,
    NeatoUnsupportedDevice,
)
from pybotvac.robot import SUPPORTED_SERVICES, Robot
from pybotvac.vorwerk import Vorwerk
from requests import RequestException, Response

from .const import (
    ACTION,
    ALERTS,
    DEFAULT_ENDPOINT,
    ERRORS,
    MODE,
    ROBOT_ACTIVE_CLEANING_ACTIONS,
    ROBOT_STATE_BUSY,
    ROBOT_STATE_ERROR,
    ROBOT_STATE_IDLE,
    ROBOT_STATE_PAUSE,
    ROBOT_SUSPENDED_ACTIONS,
    SERVICE_CUSTOM_CLEANING,
    VORWERK_DOMAIN,
    VORWERK_PLATFORMS,
    VORWERK_ROBOT_ENDPOINT,
    VORWERK_ROBOT_NAME,
    VORWERK_ROBOT_SECRET,
    VORWERK_ROBOT_SERIAL,
    VORWERK_ROBOT_TRAITS,
    VORWERK_ROBOTS,
    VORWERK_VR7_ID_TOKEN,
    VORWERK_VR7_ROBOT_FIRMWARE,
    VORWERK_VR7_ROBOT_ID,
    VORWERK_VR7_ROBOT_MODEL,
    VORWERK_VR7_ROBOT_NAME,
    VORWERK_VR7_ROBOT_VENDOR,
    VORWERK_VR7_ROBOTS,
)
from .coordinator import (
    VorwerkDataUpdateCoordinator,
    clear_robot_job,
    robot_job_futures,
)
from .diagnostics import (
    call_pybotvac,
    exception_summary,
    robot_log_id,
    timed_robot_call,
)
from .log import async_configure_version_logging, get_logger
from .vr7 import VorwerkVr7Runtime

_LOGGER = get_logger(__name__)

PLATFORMS = list(VORWERK_PLATFORMS)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(VORWERK_DOMAIN)

CUSTOM_CLEANING_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Optional("mode", default=2): vol.All(vol.Coerce(int), vol.In((1, 2))),
        vol.Optional("navigation", default=1): vol.All(
            vol.Coerce(int), vol.In((1, 2, 3))
        ),
        vol.Optional("category", default=4): vol.All(
            vol.Coerce(int), vol.In((2, 4))
        ),
        vol.Optional("zone"): cv.string,
    }
)


@dataclass(slots=True)
class VorwerkRobotRuntime:
    """Runtime objects for a single robot."""

    state: VorwerkRobotState
    coordinator: VorwerkDataUpdateCoordinator


@dataclass(slots=True)
class VorwerkRuntimeData:
    """Runtime data stored on the config entry."""

    robots: list[VorwerkRobotRuntime]
    vr7_robots: list[VorwerkVr7Runtime] = field(default_factory=list)


VorwerkConfigEntry = ConfigEntry[VorwerkRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Vorwerk integration."""
    version = await async_configure_version_logging(hass)
    _LOGGER.info("Vorwerk integration version: %s", version)
    service.async_register_platform_entity_service(
        hass,
        VORWERK_DOMAIN,
        SERVICE_CUSTOM_CLEANING,
        entity_domain=VACUUM_DOMAIN,
        schema=CUSTOM_CLEANING_SCHEMA,
        func="async_custom_cleaning",
        required_features=[VacuumEntityFeature.START],
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VorwerkConfigEntry) -> bool:
    """Set up Vorwerk from a config entry."""
    robots = await _async_create_robots(hass, entry.data[VORWERK_ROBOTS])
    _register_vr7_devices(hass, entry)
    await _async_migrate_schedule_switch_entities(hass, entry, robots)
    await _async_reset_entity_display_names(hass, entry, robots)
    runtime_robots: list[VorwerkRobotRuntime] = []
    vr7_runtime_robots = _create_vr7_runtimes(hass, entry)

    for robot in robots:
        robot_state = VorwerkRobotState(robot)
        runtime_robots.append(
            VorwerkRobotRuntime(
                state=robot_state,
                coordinator=VorwerkDataUpdateCoordinator(
                    hass,
                    config_entry=entry,
                    robot_state=robot_state,
                ),
            )
        )

    await asyncio.gather(
        *(
            robot_runtime.coordinator.async_refresh()
            for robot_runtime in runtime_robots
        )
    )

    entry.runtime_data = VorwerkRuntimeData(
        robots=runtime_robots,
        vr7_robots=vr7_runtime_robots,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for vr7_runtime in vr7_runtime_robots:
        vr7_runtime.start()
    return True


def _create_vr7_runtimes(
    hass: HomeAssistant, entry: VorwerkConfigEntry
) -> list[VorwerkVr7Runtime]:
    """Create VR7 runtimes only for entries that contain a VR7 token."""
    id_token = entry.data.get(VORWERK_VR7_ID_TOKEN)
    if not isinstance(id_token, str) or not id_token:
        return []
    return [
        VorwerkVr7Runtime(
            async_get_clientsession(hass),
            robot,
            id_token,
            hass.config.language,
        )
        for robot in entry.data.get(VORWERK_VR7_ROBOTS, [])
    ]


def _register_vr7_devices(hass: HomeAssistant, entry: VorwerkConfigEntry) -> None:
    """Register discovered VR7 devices without adding control entities yet."""
    device_registry = dr.async_get(hass)
    for robot in entry.data.get(VORWERK_VR7_ROBOTS, []):
        robot_id = robot[VORWERK_VR7_ROBOT_ID]
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(VORWERK_DOMAIN, f"vr7_{robot_id}")},
            manufacturer=robot[VORWERK_VR7_ROBOT_VENDOR] or "Vorwerk",
            model=robot[VORWERK_VR7_ROBOT_MODEL] or None,
            name=robot[VORWERK_VR7_ROBOT_NAME],
            sw_version=robot[VORWERK_VR7_ROBOT_FIRMWARE] or None,
        )


async def async_unload_entry(hass: HomeAssistant, entry: VorwerkConfigEntry) -> bool:
    """Unload a Vorwerk config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await asyncio.gather(
            *(runtime.stop() for runtime in entry.runtime_data.vr7_robots)
        )
        for runtime in entry.runtime_data.robots:
            runtime.state.diagnostic_failures = None
    return unloaded


async def _async_migrate_schedule_switch_entities(
    hass: HomeAssistant,
    entry: VorwerkConfigEntry,
    robots: list[Robot],
) -> None:
    """Migrate legacy schedule switch entity registry entries.

    Older releases used the robot serial as the schedule switch unique ID.
    The current release uses `<serial>_schedule` so the entity ID becomes
    `switch.<robot_name>_schedule` and no longer collides conceptually with
    other robot entities.
    """
    entity_registry = er.async_get(hass)
    switch_entries = [
        registry_entry
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        )
        if registry_entry.domain == "switch"
    ]

    entries_by_unique_id = {
        registry_entry.unique_id: registry_entry for registry_entry in switch_entries
    }

    for robot in robots:
        legacy_unique_id = robot.serial
        current_unique_id = f"{robot.serial}_schedule"

        legacy_entry = entries_by_unique_id.get(legacy_unique_id)
        current_entry = entries_by_unique_id.get(current_unique_id)

        if current_entry is not None:
            update_data: dict[str, Any] = {}

            if not current_entry.entity_id.endswith("_schedule"):
                update_data["new_entity_id"] = f"{current_entry.entity_id}_schedule"

            if current_entry.name == robot.name:
                update_data["name"] = None

            if update_data:
                entity_registry.async_update_entity(
                    current_entry.entity_id,
                    **update_data,
                )

            if legacy_entry is not None:
                entity_registry.async_remove(legacy_entry.entity_id)
            continue

        if legacy_entry is None:
            continue

        update_data: dict[str, Any] = {"new_unique_id": current_unique_id}
        if not legacy_entry.entity_id.endswith("_schedule"):
            update_data["new_entity_id"] = f"{legacy_entry.entity_id}_schedule"
        if legacy_entry.name == robot.name:
            update_data["name"] = None

        entity_registry.async_update_entity(
            legacy_entry.entity_id,
            **update_data,
        )


async def _async_reset_entity_display_names(
    hass: HomeAssistant,
    entry: VorwerkConfigEntry,
    robots: list[Robot],
) -> None:
    """Reset legacy explicit entity names so translations/default names apply."""
    entity_registry = er.async_get(hass)
    robots_by_serial = {robot.serial: robot for robot in robots}

    for registry_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        robot = _find_robot_for_registry_entry(robots_by_serial, registry_entry.unique_id)
        if robot is None or registry_entry.name is None:
            continue

        if registry_entry.domain == "switch" and _is_legacy_schedule_name(
            registry_entry.name, robot.name
        ):
            entity_registry.async_update_entity(registry_entry.entity_id, name=None)
            continue

        if registry_entry.domain == "sensor" and _is_legacy_battery_name(
            registry_entry.name, robot.name
        ):
            entity_registry.async_update_entity(registry_entry.entity_id, name=None)


def _find_robot_for_registry_entry(
    robots_by_serial: dict[str, Robot], unique_id: str
) -> Robot | None:
    """Return the robot that belongs to a registry entry unique ID."""
    for suffix in ("_schedule", "_battery"):
        if unique_id.endswith(suffix):
            return robots_by_serial.get(unique_id.removesuffix(suffix))
    return robots_by_serial.get(unique_id)


def _is_legacy_schedule_name(name: str, robot_name: str) -> bool:
    """Return whether a schedule entity name should be reset to the default."""
    return name in {
        robot_name,
        f"{robot_name} Schedule",
        f"{robot_name} Zeitplan",
        f"{robot_name} Planification",
    }


def _is_legacy_battery_name(name: str, robot_name: str) -> bool:
    """Return whether a battery entity name should be reset to the default."""
    return name in {
        robot_name,
        f"{robot_name} Battery",
        f"{robot_name} Batterie",
    }


class _InitialStatusDeferred(Exception):
    """Skip pybotvac's initial status request while another job is running."""


class _DeferredStatusRobot(Robot):
    """Let pybotvac set up the connection before deferring the first request."""

    _defer_initial_status = True

    def get_robot_state(self) -> Response:
        if self._defer_initial_status:
            raise _InitialStatusDeferred
        return super().get_robot_state()


async def _async_create_robots(
    hass: HomeAssistant, robot_configs: list[dict[str, Any]]
) -> list[Robot]:
    """Create Robot objects for all configured robots."""

    def create_robot(config: dict[str, Any], defer_status: bool) -> Robot | None:
        robot = (
            _DeferredStatusRobot.__new__(_DeferredStatusRobot)
            if defer_status
            else Robot.__new__(Robot)
        )
        robot._vorwerk_compatibility_pending = True
        try:
            robot.__init__(
                serial=config[VORWERK_ROBOT_SERIAL],
                secret=config[VORWERK_ROBOT_SECRET],
                traits=config.get(VORWERK_ROBOT_TRAITS, []),
                vendor=Vorwerk(),
                name=config[VORWERK_ROBOT_NAME],
                endpoint=config.get(VORWERK_ROBOT_ENDPOINT, DEFAULT_ENDPOINT),
            )
        except _InitialStatusDeferred:
            robot._defer_initial_status = False
        except NeatoUnsupportedDevice:
            _LOGGER.warning("Skipping unsupported Vorwerk %s", robot_log_id(robot))
            return None
        except (NeatoRobotException, RequestException) as err:
            # pybotvac initializes the robot connection details before its
            # initial state request. Keep the object so its coordinator can
            # retry this individual robot without blocking the account.
            _LOGGER.warning(
                "Unable to initialize Vorwerk %s (%s); updates will be retried",
                robot_log_id(robot),
                exception_summary(err),
            )
        else:
            robot._vorwerk_compatibility_pending = False
        return robot

    async def async_create_robot(config: dict[str, Any]) -> Robot | None:
        serial = config[VORWERK_ROBOT_SERIAL]
        jobs = robot_job_futures(hass)
        previous = jobs.get(serial)
        if previous is not None and not previous.done():
            # The replacement keeps its new configuration but must not make
            # a status request until the previous executor job finishes.
            return await hass.async_add_executor_job(
                call_pybotvac, create_robot, config, True
            )

        future = hass.async_add_executor_job(
            call_pybotvac, create_robot, config, False
        )
        jobs[serial] = future
        future.add_done_callback(lambda done: clear_robot_job(jobs, serial, done))
        return await asyncio.shield(future)

    try:
        results = await asyncio.gather(
            *(
                async_create_robot(robot_config)
                for robot_config in robot_configs
            )
        )
    except (NeatoException, RequestException) as err:
        raise ConfigEntryNotReady(
            f"Unable to connect to Vorwerk robots ({exception_summary(err)})"
        ) from None

    robots = [robot for robot in results if robot is not None]
    if robot_configs and not robots:
        raise ConfigEntryNotReady("No supported Vorwerk robots found")
    return robots


class VorwerkRobotState:
    """Wrap a pybotvac robot with Home Assistant friendly state helpers."""

    def __init__(self, robot: Robot) -> None:
        """Initialize the robot state wrapper."""
        self.robot = robot
        self.robot_state: dict[str, Any] = {}
        self.robot_info: dict[str, Any] = {}
        self.diagnostic_failures: set[str] | None = set()
        self._compatibility_pending = (
            getattr(robot, "_vorwerk_compatibility_pending", False) is True
        )

    @property
    def available(self) -> bool:
        """Return whether the latest robot state is available."""
        return bool(self.robot_state)

    @property
    def compatibility_pending(self) -> bool:
        """Return whether constructor compatibility still needs confirmation."""
        return self._compatibility_pending

    def update(self) -> None:
        """Refresh robot information and state from the API."""
        _LOGGER.debug("Refreshing Vorwerk robot state for %s", robot_log_id(self.robot))
        self._update_robot_info()
        self._update_robot_state()

    def _update_robot_info(self) -> None:
        """Fetch static robot information once."""
        if self.robot_info:
            return

        try:
            response_data = (
                timed_robot_call(
                    _LOGGER,
                    self.robot,
                    "get_general_info",
                    self.robot.get_general_info,
                    failures=self.diagnostic_failures,
                )
                .json()
                .get("data")
            )
        except NeatoRobotException:
            return

        if isinstance(response_data, dict):
            self.robot_info = response_data

    def _update_robot_state(self) -> None:
        """Fetch the latest dynamic robot state."""
        try:
            state = timed_robot_call(
                _LOGGER,
                self.robot,
                "get_robot_state",
                lambda: self.robot.state,
                failures=self.diagnostic_failures,
            )
        except NeatoRobotException:
            self.robot_state = {}
            raise

        if isinstance(state, dict):
            self._validate_pending_compatibility(state)
            self.robot_state = state
            _LOGGER.debug("Vorwerk state refreshed for %s", robot_log_id(self.robot))
            return

        self.robot_state = {}

    def _validate_pending_compatibility(self, state: dict[str, Any]) -> None:
        """Complete the constructor compatibility check after recovery."""
        if not self._compatibility_pending:
            return

        available_services = state.get("availableServices")
        service_version = (
            available_services.get("houseCleaning")
            if isinstance(available_services, dict)
            else None
        )
        if service_version not in SUPPORTED_SERVICES:
            self.robot_state = {}
            raise NeatoUnsupportedDevice(
                "Service houseCleaning is not supported by this robot"
            )

        self._compatibility_pending = False

    @property
    def activity(self) -> VacuumActivity | None:
        """Return the current Home Assistant vacuum activity."""
        if not self.available:
            return None

        state = self.robot_state.get("state")
        if self.charging or self.docked:
            return VacuumActivity.DOCKED
        if state == ROBOT_STATE_IDLE:
            return VacuumActivity.IDLE
        if state == ROBOT_STATE_BUSY:
            action = self.robot_state.get("action")
            if action in ROBOT_ACTIVE_CLEANING_ACTIONS:
                return VacuumActivity.CLEANING
            if action in ROBOT_SUSPENDED_ACTIONS:
                return VacuumActivity.PAUSED
            return VacuumActivity.RETURNING
        if state == ROBOT_STATE_PAUSE:
            return VacuumActivity.PAUSED
        if state == ROBOT_STATE_ERROR:
            return VacuumActivity.ERROR
        return None

    @property
    def docked(self) -> bool | None:
        """Return whether the robot is docked."""
        if not self.available:
            return None

        details = self.robot_state.get("details", {})
        return self.robot_state.get("state") == ROBOT_STATE_IDLE and details.get(
            "isDocked", False
        )

    @property
    def charging(self) -> bool | None:
        """Return whether the robot is charging."""
        if not self.available:
            return None

        details = self.robot_state.get("details", {})
        return self.robot_state.get("state") == ROBOT_STATE_IDLE and details.get(
            "isCharging", False
        )

    @property
    def alert(self) -> str | None:
        """Return the translated robot alert, if any."""
        if not self.available:
            return None

        alert = self.robot_state.get("alert")
        if alert is None:
            return None
        return ALERTS.get(alert, str(alert))

    @property
    def status(self) -> str | None:
        """Return a human readable status string."""
        if not self.available:
            return None

        activity = self.activity
        if activity == VacuumActivity.ERROR:
            return self._error_status()
        if self.alert:
            return self.alert
        if activity == VacuumActivity.DOCKED:
            if self.charging:
                return "Charging"
            if self.docked:
                return "Docked"
        if activity == VacuumActivity.IDLE:
            return "Stopped"
        if activity == VacuumActivity.CLEANING:
            return self._cleaning_status()
        if activity == VacuumActivity.PAUSED:
            if self.robot_state.get("action") in ROBOT_SUSPENDED_ACTIONS:
                return self._cleaning_status()
            return "Paused"
        if activity == VacuumActivity.RETURNING:
            return "Returning"
        return None

    def _error_status(self) -> str | None:
        """Return the translated error status."""
        error = self.robot_state.get("error")
        if error is None:
            return None
        return ERRORS.get(error, str(error))

    def _cleaning_status(self) -> str:
        """Return a status string for an active cleaning run."""
        cleaning = self.robot_state.get("cleaning", {})
        status_items = [
            MODE.get(cleaning.get("mode")),
            ACTION.get(self.robot_state.get("action")),
        ]

        boundary_name = cleaning.get("boundary", {}).get("name")
        if boundary_name:
            status_items.append(boundary_name)

        return " ".join(item for item in status_items if item)

    @property
    def battery_level(self) -> int | None:
        """Return the battery level percentage."""
        if not self.available:
            return None

        charge = self.robot_state.get("details", {}).get("charge")
        if charge is None:
            return None

        try:
            return int(charge)
        except (TypeError, ValueError):
            return None

    @property
    def schedule_enabled(self) -> bool | None:
        """Return whether the robot schedule is enabled."""
        if not self.available:
            return None
        return bool(self.robot_state.get("details", {}).get("isScheduleEnabled"))

    @property
    def device_info(self) -> DeviceInfo:
        """Return Home Assistant device information."""
        return DeviceInfo(
            identifiers={(VORWERK_DOMAIN, self.robot.serial)},
            manufacturer="Vorwerk",
            model=self.robot_info.get("model"),
            name=self.robot.name,
            sw_version=self.robot_info.get("firmware"),
        )
