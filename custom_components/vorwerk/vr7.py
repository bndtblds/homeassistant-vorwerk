"""Orbital device discovery for newer Vorwerk robots.

The Orbital API details were verified with help from @jmzg93, the original
developer of the Kobold VR7 Home Assistant integration.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from time import monotonic
from typing import Any
from uuid import uuid4

import aiohttp
import requests
from homeassistant.components.vacuum import VacuumActivity
from homeassistant.helpers.entity import DeviceInfo

from .const import (
    COMPANION_APP_HEADERS,
    COMPANION_HOST,
    COMPANION_WS_URL,
    VORWERK_DOMAIN,
    VORWERK_VR7_ROBOT_FIRMWARE,
    VORWERK_VR7_ROBOT_ID,
    VORWERK_VR7_ROBOT_MODEL,
    VORWERK_VR7_ROBOT_NAME,
    VORWERK_VR7_ROBOT_SERIAL,
    VORWERK_VR7_ROBOT_VENDOR,
)
from .diagnostics import timed_cloud_call
from .log import get_logger

_LOGGER = get_logger(__name__)

ORBITAL_ROBOT_LIST_URL = "https://orbital.ksecosys.com/users/me/robots"
ORBITAL_ACCEPT = "application/vnd.neato.orbital-http.v1+json"
ORBITAL_TIMEOUT = 10
COMPANION_RECONNECT_DELAYS = (1, 5, 30, 60, 300)
COMPANION_HEARTBEAT_INTERVAL = 30
COMPANION_STATUS_INTERVAL = 5 * 60
COMPANION_STATUS_TIMEOUT = 30


class VorwerkVr7RobotListResponseError(Exception):
    """Raised when Orbital returns an invalid robot list."""


class VorwerkVr7DiscoveryClient:
    """Fetch newer Vorwerk robots from Orbital."""

    def __init__(self, id_token: str) -> None:
        """Initialize the client with the shared Auth0 ID token."""
        self._id_token = id_token

    def fetch_robot_list(self) -> list[dict[str, str]]:
        """Fetch and validate the Orbital robot list."""
        response = timed_cloud_call(
            _LOGGER,
            "Orbital robot list request",
            self._request_robot_list,
        )
        return timed_cloud_call(
            _LOGGER,
            "Orbital robot list validation",
            self._validate_robot_list_response,
            response,
        )

    def _request_robot_list(self) -> requests.Response:
        """Request the Orbital device list with the shared token."""
        response = requests.get(
            ORBITAL_ROBOT_LIST_URL,
            headers={
                "Accept": ORBITAL_ACCEPT,
                "Authorization": f"Auth0Bearer {self._id_token}",
            },
            timeout=ORBITAL_TIMEOUT,
        )
        response.raise_for_status()
        return response

    @staticmethod
    def _validate_robot_list_response(response: Any) -> list[dict[str, str]]:
        """Return the non-sensitive device metadata needed by Home Assistant."""
        try:
            cloud_robots = response.json()
        except (TypeError, ValueError):
            raise VorwerkVr7RobotListResponseError from None

        if not isinstance(cloud_robots, list):
            raise VorwerkVr7RobotListResponseError

        robots: list[dict[str, str]] = []
        for robot in cloud_robots:
            if not isinstance(robot, dict):
                raise VorwerkVr7RobotListResponseError

            robot_id = robot.get("id")
            name = robot.get("name")
            if not isinstance(robot_id, str) or not robot_id:
                raise VorwerkVr7RobotListResponseError
            if not isinstance(name, str) or not name:
                raise VorwerkVr7RobotListResponseError

            optional_fields = {
                VORWERK_VR7_ROBOT_SERIAL: robot.get("serial", ""),
                VORWERK_VR7_ROBOT_MODEL: robot.get("model_name", ""),
                VORWERK_VR7_ROBOT_FIRMWARE: robot.get("firmware", ""),
                VORWERK_VR7_ROBOT_VENDOR: robot.get("vendor", "Vorwerk"),
            }
            if not all(isinstance(value, str) for value in optional_fields.values()):
                raise VorwerkVr7RobotListResponseError

            robots.append(
                {
                    VORWERK_VR7_ROBOT_ID: robot_id,
                    VORWERK_VR7_ROBOT_NAME: name,
                    **optional_fields,
                }
            )

        return robots


class VorwerkVr7AuthenticationError(Exception):
    """Raised when Companion rejects the account token."""


class VorwerkVr7MessageError(Exception):
    """Raised when a Companion message has an invalid structure."""


class VorwerkVr7ChannelError(Exception):
    """Raised when Phoenix reports a robot channel failure."""


@dataclass(frozen=True, slots=True)
class VorwerkVr7State:
    """Latest state received for one VR7."""

    activity: VacuumActivity | None = None
    status: str | None = None
    battery_level: int | None = None
    available: bool = False


class VorwerkVr7Runtime:
    """Maintain one independent Companion connection for one VR7."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        robot: dict[str, str],
        id_token: str,
        language: str,
    ) -> None:
        """Initialize an isolated robot runtime."""
        self._session = session
        self.robot = robot
        self._id_token = id_token
        normalized_language = language.replace("_", "-")
        language_parts = normalized_language.split("-")
        self._language = (
            f"{language_parts[0].lower()}-{language_parts[-1].upper()}"
            if len(language_parts[0]) == 2
            else normalized_language
        )
        self._listeners: set[Callable[[], None]] = set()
        self._task: asyncio.Task[None] | None = None
        self._websocket: aiohttp.ClientWebSocketResponse | None = None
        self._stopping = False
        self._failed_operations: set[str] = set()
        self._connection_received_status = False
        self._ref_counter = 0
        self.state = VorwerkVr7State()

    @property
    def robot_id(self) -> str:
        """Return the stable Orbital device ID."""
        return self.robot[VORWERK_VR7_ROBOT_ID]

    @property
    def unique_id(self) -> str:
        """Return the backend-specific Home Assistant ID."""
        return f"vr7_{self.robot_id}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return reliable Orbital device metadata."""
        model = self.robot[VORWERK_VR7_ROBOT_MODEL] or None
        return DeviceInfo(
            identifiers={(VORWERK_DOMAIN, self.unique_id)},
            manufacturer=self.robot[VORWERK_VR7_ROBOT_VENDOR] or "Vorwerk",
            model=model,
            name=self.robot[VORWERK_VR7_ROBOT_NAME],
            sw_version=self.robot[VORWERK_VR7_ROBOT_FIRMWARE] or None,
        )

    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Subscribe an entity to state changes."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def start(self) -> None:
        """Start the background connection loop."""
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Close the WebSocket and wait for the background task."""
        self._stopping = True
        if self._websocket is not None and not self._websocket.closed:
            await self._websocket.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._websocket = None

    async def _run(self) -> None:
        retry = 0
        while not self._stopping:
            self._connection_received_status = False
            try:
                bearer = await self._fetch_websocket_bearer()
                self._websocket = await self._session.ws_connect(
                    COMPANION_WS_URL,
                    headers=self._headers(authorization=bearer),
                    autoping=True,
                )
                self._ref_counter = 0
                await self._join_robot_channel(self._websocket)
                await self._listen(self._websocket)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - Log safe metadata only.
                operation = (
                    "Companion authentication"
                    if isinstance(err, VorwerkVr7AuthenticationError)
                    else "Companion connection"
                )
                if operation not in self._failed_operations:
                    if isinstance(err, aiohttp.ClientResponseError):
                        delay = COMPANION_RECONNECT_DELAYS[
                            min(
                                0 if self._connection_received_status else retry,
                                len(COMPANION_RECONNECT_DELAYS) - 1,
                            )
                        ]
                        try:
                            message = HTTPStatus(err.status).phrase
                        except ValueError:
                            message = "HTTP error"
                        _LOGGER.warning(
                            "Vorwerk %s failed (HTTP status %s: %s); "
                            "retrying in %s seconds",
                            operation,
                            err.status,
                            message,
                            delay,
                        )
                    else:
                        _LOGGER.warning(
                            "Vorwerk %s failed (%s)",
                            operation,
                            type(err).__name__,
                        )
                    self._failed_operations.add(operation)
            finally:
                self._set_unavailable()
                if self._websocket is not None and not self._websocket.closed:
                    await self._websocket.close()
                self._websocket = None

            if self._stopping:
                return
            if self._connection_received_status:
                retry = 0
                self._failed_operations.clear()
            delay = COMPANION_RECONNECT_DELAYS[
                min(retry, len(COMPANION_RECONNECT_DELAYS) - 1)
            ]
            retry += 1
            await asyncio.sleep(delay)

    async def _fetch_websocket_bearer(self) -> str:
        """Exchange the stored account token for a short-lived bearer."""
        url = f"{COMPANION_HOST}/api/v1/profile/login"
        async with self._session.post(
            url,
            headers=self._headers(authorization=f"Bearer {self._id_token}"),
        ) as response:
            await response.read()
            if response.status in (401, 403):
                raise VorwerkVr7AuthenticationError
            if response.status != 200:
                raise aiohttp.ClientResponseError(
                    response.request_info,
                    response.history,
                    status=response.status,
                )
            authorization = response.headers.get("Authorization")
            if not authorization:
                raise VorwerkVr7AuthenticationError
            return authorization

    def _headers(self, authorization: str) -> dict[str, str]:
        """Build Companion headers without logging their values."""
        return {
            **COMPANION_APP_HEADERS,
            "Accept-Language": self._language,
            "Authorization": authorization,
        }

    async def _join_robot_channel(
        self, websocket: aiohttp.ClientWebSocketResponse
    ) -> None:
        """Join only this robot's channel and request its current state."""
        topic = f"robots:{self.robot_id}"
        join_ref = self._next_ref()
        await websocket.send_json(
            [join_ref, self._next_ref(), topic, "phx_join", {}]
        )
        await self._request_last_state(websocket, join_ref)

    async def _request_last_state(
        self,
        websocket: aiohttp.ClientWebSocketResponse,
        join_ref: str,
    ) -> None:
        """Actively request this robot's current status."""
        await websocket.send_json(
            [
                join_ref,
                self._next_ref(),
                f"robots:{self.robot_id}",
                "last_state",
                {"request_id": str(uuid4())},
            ]
        )

    async def _listen(self, websocket: aiohttp.ClientWebSocketResponse) -> None:
        """Receive states, probe inactive robots, and keep Phoenix alive."""
        join_ref = "1"
        heartbeat_deadline = monotonic() + COMPANION_HEARTBEAT_INTERVAL
        status_deadline = monotonic() + COMPANION_STATUS_TIMEOUT
        status_request_pending = True
        while not self._stopping and not websocket.closed:
            now = monotonic()
            if now >= heartbeat_deadline:
                await websocket.send_json(
                    [None, self._next_ref(), "phoenix", "heartbeat", {}]
                )
                heartbeat_deadline = now + COMPANION_HEARTBEAT_INTERVAL
            receive_timeout = min(
                max(0, heartbeat_deadline - now),
                max(0, status_deadline - now),
            )
            try:
                message = await asyncio.wait_for(
                    websocket.receive(), timeout=receive_timeout
                )
            except TimeoutError:
                now = monotonic()
                if now >= status_deadline:
                    if status_request_pending:
                        raise VorwerkVr7MessageError from None
                    await self._request_last_state(websocket, join_ref)
                    status_request_pending = True
                    status_deadline = now + COMPANION_STATUS_TIMEOUT
                    continue
                continue

            if message.type == aiohttp.WSMsgType.TEXT:
                try:
                    parsed = self._decode_message(message.data)
                except VorwerkVr7MessageError:
                    continue
                if self._is_channel_failure(parsed):
                    raise VorwerkVr7ChannelError
                try:
                    valid, _changed = self._process_message(parsed)
                except (KeyError, VorwerkVr7MessageError):
                    continue
                if valid:
                    self._connection_received_status = True
                    self._failed_operations.clear()
                    status_request_pending = False
                    status_deadline = monotonic() + COMPANION_STATUS_INTERVAL
            elif message.type in {
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.ERROR,
            }:
                return

    def _next_ref(self) -> str:
        """Return the next Phoenix message reference."""
        self._ref_counter += 1
        return str(self._ref_counter)

    def _decode_message(self, raw_message: str) -> Any:
        """Decode one Companion message."""
        try:
            return json.loads(raw_message)
        except (TypeError, ValueError):
            raise VorwerkVr7MessageError from None

    def _is_channel_failure(self, message: Any) -> bool:
        """Return whether Phoenix reported a failure for this robot channel."""
        if not isinstance(message, list) or len(message) < 5:
            return False
        if message[2] != f"robots:{self.robot_id}":
            return False
        event = message[3]
        if not isinstance(event, str):
            return False
        if event in {"phx_error", "phx_close"}:
            return True
        payload = message[4]
        return (
            event == "phx_reply"
            and isinstance(payload, dict)
            and payload.get("status") == "error"
        )

    def process_message(self, raw_message: str) -> bool:
        """Apply a valid message for this robot, returning whether state changed."""
        try:
            message = self._decode_message(raw_message)
            _valid, changed = self._process_message(message)
        except (KeyError, VorwerkVr7MessageError):
            return False
        return changed

    def _process_message(self, message: Any) -> tuple[bool, bool]:
        """Apply a decoded status and distinguish validity from state changes."""
        body = self._message_body(message)
        new_state = self._parse_state(body)
        if new_state == self.state:
            return True, False
        self.state = new_state
        for listener in tuple(self._listeners):
            listener()
        return True, True

    def _message_body(self, message: Any) -> dict[str, Any]:
        """Return a state body only when it belongs to this robot."""
        if isinstance(message, list):
            if len(message) < 5 or message[2] != f"robots:{self.robot_id}":
                raise VorwerkVr7MessageError
            event = message[3]
            payload = message[4]
            if not isinstance(event, str) or not isinstance(payload, dict):
                raise VorwerkVr7MessageError
            if event == "phx_reply":
                response = payload.get("response", {})
                if not isinstance(response, dict):
                    raise VorwerkVr7MessageError
                body = response.get("body")
            elif event == "last_state":
                body = payload.get("body")
            elif event in {"cleaning_state", "state_changed"}:
                body = payload.get("state")
            else:
                raise VorwerkVr7MessageError
        elif isinstance(message, dict) and message.get("event_type") == "state_changed":
            payload = message.get("payload")
            if not isinstance(payload, dict):
                raise VorwerkVr7MessageError
            message_robot_id = payload.get("robot_id") or payload.get("robotId")
            if message_robot_id != self.robot_id:
                raise VorwerkVr7MessageError
            body = payload.get("state")
        else:
            raise VorwerkVr7MessageError

        if not isinstance(body, dict):
            raise VorwerkVr7MessageError
        return body

    @staticmethod
    def _parse_state(body: dict[str, Any]) -> VorwerkVr7State:
        """Map the minimal Companion status fields used by Home Assistant."""
        state = body.get("state")
        action = body.get("action")
        details = body.get("details", {})
        errors = body.get("errors", [])
        if errors is None:
            errors = []
        if not isinstance(details, dict) or not isinstance(errors, list):
            raise VorwerkVr7MessageError
        if state is not None and not isinstance(state, str):
            raise VorwerkVr7MessageError
        if action is not None and not isinstance(action, str):
            raise VorwerkVr7MessageError
        has_state = isinstance(state, str) and bool(state)
        has_action = isinstance(action, str) and bool(action)
        if not (has_state or has_action or errors):
            raise VorwerkVr7MessageError

        if errors:
            activity = VacuumActivity.ERROR
            first_error = errors[0] if isinstance(errors[0], dict) else {}
            error_code = first_error.get("code")
            status = _readable_status(error_code) if isinstance(error_code, str) else "Error"
        elif state == "paused":
            activity = VacuumActivity.PAUSED
            status = "Paused"
        elif action in {"cleaning", "fast_mapping", "mapping", "map_creation", "spot_cleaning"}:
            activity = VacuumActivity.CLEANING
            status = _readable_status(action)
        elif action in {"docking", "returning", "going_home"}:
            activity = VacuumActivity.RETURNING
            status = "Returning"
        elif state == "idle" and details.get("is_docked") is True:
            activity = VacuumActivity.DOCKED
            status = "Charging" if details.get("is_charging") else "Docked"
        elif state == "idle":
            activity = VacuumActivity.IDLE
            status = "Stopped"
        elif state == "busy":
            activity = VacuumActivity.CLEANING
            status = _readable_status(action) if isinstance(action, str) else "Busy"
        else:
            activity = None
            status = _readable_status(state) if isinstance(state, str) else None

        charge = details.get("charge")
        if isinstance(charge, bool):
            battery_level = None
        elif isinstance(charge, (int, float)) and 0 <= charge <= 100:
            battery_level = int(charge)
        else:
            battery_level = None

        return VorwerkVr7State(
            activity=activity,
            status=status,
            battery_level=battery_level,
            available=True,
        )

    def _set_unavailable(self) -> None:
        """Mark only this robot unavailable and notify once."""
        if not self.state.available:
            return
        self.state = VorwerkVr7State(
            activity=self.state.activity,
            status=self.state.status,
            battery_level=self.state.battery_level,
            available=False,
        )
        for listener in tuple(self._listeners):
            listener()


def _readable_status(value: str | None) -> str | None:
    """Return a small English status without exposing cloud payload data."""
    if value is None:
        return None
    return value.replace("_", " ").capitalize()
