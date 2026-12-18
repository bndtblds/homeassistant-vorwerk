"""Tests for isolated VR7 Companion runtimes and entities."""
from __future__ import annotations

import asyncio
import json
import logging
from http import HTTPStatus
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.components.vacuum import VacuumActivity, VacuumEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.vorwerk.log import async_configure_version_logging
from custom_components.vorwerk.sensor import VorwerkVr7BatterySensor
from custom_components.vorwerk.vacuum import ATTR_STATUS, VorwerkVr7VacuumEntity
from custom_components.vorwerk.vr7 import (
    VorwerkVr7AuthenticationError,
    VorwerkVr7ChannelError,
    VorwerkVr7MessageError,
    VorwerkVr7Runtime,
    VorwerkVr7State,
)


def _robot(robot_id: str = "robot-one") -> dict[str, str]:
    return {
        "id": robot_id,
        "name": "Living room",
        "serial": "private-serial",
        "model": "VR7",
        "firmware": "1.2.3",
        "vendor": "Vorwerk",
    }


def _runtime(robot_id: str = "robot-one") -> VorwerkVr7Runtime:
    return VorwerkVr7Runtime(MagicMock(), _robot(robot_id), "private-token", "de-DE")


def _message(robot_id: str, *, charge: int = 73, action: str = "cleaning") -> str:
    return json.dumps(
        [
            "1",
            "3",
            f"robots:{robot_id}",
            "last_state",
            {
                "body": {
                    "action": action,
                    "state": "busy",
                    "details": {"charge": charge},
                }
            },
        ]
    )


def _cleaning_message(robot_id: str = "robot-one") -> str:
    return json.dumps(
        [
            "1",
            "3",
            f"robots:{robot_id}",
            "cleaning_state",
            {
                "state": {
                    "action": "cleaning",
                    "state": "busy",
                    "details": {"charge": 73},
                    "errors": None,
                }
            },
        ]
    )


def test_vr7_messages_are_owned_by_device_and_duplicates_are_ignored() -> None:
    """Never apply another robot's status or emit the same state twice."""
    first = _runtime("first-id")
    second = _runtime("second-id")
    first_listener = MagicMock()
    second_listener = MagicMock()
    first.async_add_listener(first_listener)
    second.async_add_listener(second_listener)

    assert first.process_message(_message("first-id", charge=61))
    assert not first.process_message(_message("first-id", charge=61))
    assert not second.process_message(_message("first-id", charge=61))

    assert first.state.battery_level == 61
    assert first.state.activity is VacuumActivity.CLEANING
    assert not second.state.available
    first_listener.assert_called_once_with()
    second_listener.assert_not_called()


@pytest.mark.parametrize(
    "raw_message",
    [
        "not-json",
        "{}",
        json.dumps(["1", "2", "robots:robot-one", "phx_reply", {"response": {}}]),
        json.dumps({"event_type": "state_changed", "payload": {"robot_id": "other"}}),
        json.dumps(
            {
                "event_type": "state_changed",
                "payload": {"state": {"state": "idle", "details": {}}},
            }
        ),
    ],
)
def test_vr7_rejects_malformed_and_mismatched_messages(raw_message: str) -> None:
    """Keep malformed and explicitly mismatched events out of robot state."""
    runtime = _runtime()
    assert not runtime.process_message(raw_message)
    assert runtime.state == VorwerkVr7State()


def test_vr7_plain_event_updates_only_matching_robot() -> None:
    """Support Companion's plain state event with an explicit device ID."""
    runtime = _runtime()
    message = json.dumps(
        {
            "event_type": "state_changed",
            "payload": {
                "robot_id": "robot-one",
                "state": {
                    "state": "idle",
                    "details": {
                        "charge": 100,
                        "is_docked": True,
                        "is_charging": True,
                    },
                },
            },
        }
    )
    assert runtime.process_message(message)
    assert runtime.state == VorwerkVr7State(
        activity=VacuumActivity.DOCKED,
        status="Charging",
        battery_level=100,
        available=True,
    )


def test_vr7_cleaning_state_accepts_null_errors() -> None:
    """Accept the observed cleaning event without reporting a false error."""
    runtime = _runtime()

    assert runtime.process_message(_cleaning_message())
    assert runtime.state == VorwerkVr7State(
        activity=VacuumActivity.CLEANING,
        status="Cleaning",
        battery_level=73,
        available=True,
    )


@pytest.mark.parametrize(
    ("body", "activity", "status", "battery"),
    [
        (
            {"errors": [{"code": "brush_stuck"}], "details": {"charge": 10}},
            VacuumActivity.ERROR,
            "Brush stuck",
            10,
        ),
        (
            {"action": "docking", "state": "busy", "details": {"charge": 20.9}},
            VacuumActivity.RETURNING,
            "Returning",
            20,
        ),
        (
            {"state": "paused", "details": {"charge": True}},
            VacuumActivity.PAUSED,
            "Paused",
            None,
        ),
        (
            {
                "action": "cleaning",
                "state": "paused",
                "details": {"charge": 50},
            },
            VacuumActivity.PAUSED,
            "Paused",
            50,
        ),
        (
            {"state": "idle", "details": {"charge": 101}},
            VacuumActivity.IDLE,
            "Stopped",
            None,
        ),
        (
            {"state": "new_state", "details": {}},
            None,
            "New state",
            None,
        ),
    ],
)
def test_vr7_status_mapping(
    body: dict, activity: VacuumActivity | None, status: str, battery: int | None
) -> None:
    """Map supported Companion states without trusting malformed battery data."""
    state = VorwerkVr7Runtime._parse_state(body)
    assert state.activity is activity
    assert state.status == status
    assert state.battery_level == battery
    assert state.available


@pytest.mark.parametrize(
    "body",
    [
        {"details": []},
        {"state": "idle", "details": {}, "errors": {}},
        {"state": "idle", "details": {}, "errors": False},
        {"state": "idle", "details": {}, "errors": "invalid"},
        {"state": "idle", "details": {}, "errors": 0},
    ],
)
def test_vr7_rejects_malformed_state_fields(body: dict) -> None:
    """Reject wrong field types instead of emitting a false robot state."""
    with pytest.raises(VorwerkVr7MessageError):
        VorwerkVr7Runtime._parse_state(body)


def test_vr7_vacuum_and_battery_metadata() -> None:
    """Expose read-only status and battery with backend-specific unique IDs."""
    runtime = _runtime()
    runtime.process_message(_message("robot-one"))
    vacuum = VorwerkVr7VacuumEntity(runtime)
    battery = VorwerkVr7BatterySensor(runtime)

    assert vacuum.unique_id == "vr7_robot-one"
    assert vacuum.supported_features == VacuumEntityFeature.STATE
    assert vacuum.activity is VacuumActivity.CLEANING
    assert vacuum.extra_state_attributes == {ATTR_STATUS: "Cleaning"}
    assert vacuum.available
    assert battery.unique_id == "vr7_robot-one_battery"
    assert battery.native_value == 73
    assert battery.available
    assert vacuum.device_info == battery.device_info == runtime.device_info


async def test_vr7_entities_subscribe_and_unsubscribe() -> None:
    """Entity removal must detach all runtime listeners."""
    runtime = _runtime()
    vacuum = VorwerkVr7VacuumEntity(runtime)
    battery = VorwerkVr7BatterySensor(runtime)
    vacuum.hass = MagicMock()
    battery.hass = MagicMock()
    vacuum.async_write_ha_state = MagicMock()
    battery.async_write_ha_state = MagicMock()

    await vacuum.async_added_to_hass()
    await battery.async_added_to_hass()
    assert len(runtime._listeners) == 2
    await vacuum.async_will_remove_from_hass()
    await battery.async_will_remove_from_hass()
    assert runtime._listeners == set()


class _ProfileResponse:
    def __init__(self, status: int, authorization: str | None = None) -> None:
        self.status = status
        self.headers = {}
        if authorization is not None:
            self.headers["Authorization"] = authorization
        self.request_info = MagicMock()
        self.history = ()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def read(self) -> bytes:
        return b"private response ignored"


@pytest.mark.parametrize(
    ("response", "expected", "error"),
    [
        (_ProfileResponse(200, "Bearer websocket"), "Bearer websocket", None),
        (_ProfileResponse(401), None, VorwerkVr7AuthenticationError),
        (_ProfileResponse(200), None, VorwerkVr7AuthenticationError),
        (_ProfileResponse(503), None, aiohttp.ClientResponseError),
    ],
)
async def test_companion_bearer_exchange(response, expected, error) -> None:
    """Handle success, account authentication errors, and service failures."""
    runtime = _runtime()
    runtime._session.post = MagicMock(return_value=response)

    if error is not None:
        with pytest.raises(error):
            await runtime._fetch_websocket_bearer()
    else:
        assert await runtime._fetch_websocket_bearer() == expected

    headers = runtime._session.post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer private-token"
    assert headers["Accept-Language"] == "de-DE"


async def test_robot_channel_and_heartbeat_use_only_target_device() -> None:
    """Join one robot topic and keep that Phoenix channel alive."""
    runtime = _runtime("target-id")
    websocket = MagicMock()
    websocket.closed = False
    websocket.send_json = AsyncMock()
    websocket.receive = AsyncMock(
        side_effect=[
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT, _message("target-id"), None
            ),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )

    await runtime._join_robot_channel(websocket)
    with patch(
        "custom_components.vorwerk.vr7.monotonic",
        side_effect=[0, 0, 0, 0, 30],
    ):
        await runtime._listen(websocket)

    assert websocket.send_json.await_args_list[0].args[0][2] == "robots:target-id"
    assert websocket.send_json.await_args_list[1].args[0][2] == "robots:target-id"
    assert websocket.send_json.await_args_list[2].args[0] == [
        None,
        "4",
        "phoenix",
        "heartbeat",
        {},
    ]


async def test_regular_status_messages_do_not_prevent_heartbeat() -> None:
    """Send Phoenix heartbeats on schedule even while robot states keep arriving."""
    runtime = _runtime()
    websocket = MagicMock()
    websocket.closed = False
    websocket.send_json = AsyncMock()
    websocket.receive = AsyncMock(
        side_effect=[
            *(
                aiohttp.WSMessage(
                    aiohttp.WSMsgType.TEXT,
                    _message("robot-one", charge=charge),
                    None,
                )
                for charge in (10, 20, 30, 40)
            ),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )

    with patch(
        "custom_components.vorwerk.vr7.monotonic",
        side_effect=[0, 0, 0, 0, 10, 10, 20, 20, 30, 30, 31],
    ):
        await runtime._listen(websocket)

    heartbeat = websocket.send_json.await_args_list[0].args[0]
    assert heartbeat[2:] == ["phoenix", "heartbeat", {}]
    assert runtime.state.battery_level == 40


async def test_nested_type_errors_are_ignored_without_reconnect() -> None:
    """Ignore malformed nested fields between valid states on one connection."""
    runtime = _runtime()
    listener = MagicMock()
    runtime.async_add_listener(listener)
    messages = [
        json.loads(_message("robot-one", charge=10)),
        [
            "1",
            "4",
            "robots:robot-one",
            "phx_reply",
            {"status": "ok", "response": []},
        ],
        ["1", "5", "robots:robot-one", [], {"body": {}}],
        [
            "1",
            "6",
            "robots:robot-one",
            "last_state",
            {"body": {"state": [], "action": "cleaning", "details": {}}},
        ],
        [
            "1",
            "7",
            "robots:robot-one",
            "last_state",
            {"body": {"state": "busy", "action": {}, "details": {}}},
        ],
        json.loads(_message("robot-one", charge=20)),
    ]
    websocket = MagicMock()
    websocket.closed = False
    websocket.receive = AsyncMock(
        side_effect=[
            *(
                aiohttp.WSMessage(
                    aiohttp.WSMsgType.TEXT, json.dumps(message), None
                )
                for message in messages
            ),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )

    await runtime._listen(websocket)

    assert runtime.state.available
    assert runtime.state.battery_level == 20
    assert runtime._connection_received_status
    assert listener.call_count == 2


@pytest.mark.parametrize(
    "event",
    [
        ["1", "2", "robots:robot-one", "phx_error", {}],
        ["1", "2", "robots:robot-one", "phx_close", {}],
        ["1", "2", "robots:robot-one", "phx_reply", {"status": "error"}],
    ],
)
async def test_channel_failures_force_reconnect(event: list) -> None:
    """Treat explicit failures of this robot channel as connection failures."""
    runtime = _runtime()
    websocket = MagicMock()
    websocket.closed = False
    websocket.receive = AsyncMock(
        return_value=aiohttp.WSMessage(
            aiohttp.WSMsgType.TEXT, json.dumps(event), None
        )
    )

    with pytest.raises(VorwerkVr7ChannelError):
        await runtime._listen(websocket)


async def test_listen_ignores_protocol_and_invalid_status_messages() -> None:
    """Process a realistic stream without mistaking noise for channel failure."""
    runtime = _runtime()
    listener = MagicMock()
    runtime.async_add_listener(listener)
    messages = [
        ["1", "2", "robots:robot-one", "phx_reply", {"status": "ok"}],
        [None, "4", "phoenix", "phx_reply", {"status": "ok"}],
        [
            "1",
            "5",
            "robots:another-robot",
            "last_state",
            {"body": {"state": "idle", "details": {"charge": 10}}},
        ],
        "not-json",
        ["1", "6", "robots:robot-one", "last_state", {"body": {}}],
        json.loads(_message("robot-one", charge=76)),
    ]
    websocket = MagicMock()
    websocket.closed = False
    websocket.receive = AsyncMock(
        side_effect=[
            *(
                aiohttp.WSMessage(
                    aiohttp.WSMsgType.TEXT,
                    message if isinstance(message, str) else json.dumps(message),
                    None,
                )
                for message in messages
            ),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )

    await runtime._listen(websocket)

    assert runtime.state.available
    assert runtime.state.battery_level == 76
    assert runtime._connection_received_status
    listener.assert_called_once_with()


async def test_cleaning_state_satisfies_initial_status_watchdog() -> None:
    """Treat the observed cleaning event as a valid initial robot state."""
    runtime = _runtime()
    websocket = MagicMock()
    websocket.closed = False
    websocket.receive = AsyncMock(
        side_effect=[
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                _cleaning_message(),
                None,
            ),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )

    await runtime._listen(websocket)

    assert runtime._connection_received_status
    assert runtime.state.available
    assert runtime.state.battery_level == 73


async def test_empty_status_does_not_reset_watchdog() -> None:
    """Keep waiting for a real state after acknowledgements and empty replies."""
    runtime = _runtime()
    websocket = MagicMock()
    websocket.closed = False
    websocket.receive = AsyncMock(
        side_effect=[
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                json.dumps(
                    [
                        "1",
                        "2",
                        "robots:robot-one",
                        "phx_reply",
                        {"status": "ok"},
                    ]
                ),
                None,
            ),
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                json.dumps(
                    ["1", "3", "robots:robot-one", "last_state", {"body": {}}]
                ),
                None,
            ),
        ]
    )
    wait_calls = 0

    async def expire_after_messages(awaitable, timeout):
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 3:
            awaitable.close()
            raise TimeoutError
        return await awaitable

    with (
        patch("custom_components.vorwerk.vr7.COMPANION_STATUS_TIMEOUT", 0),
        patch(
            "custom_components.vorwerk.vr7.asyncio.wait_for",
            expire_after_messages,
        ),
        pytest.raises(VorwerkVr7MessageError),
    ):
        await runtime._listen(websocket)

    assert not runtime.state.available
    assert not runtime._connection_received_status


async def test_full_sequence_reconnects_only_after_channel_failure() -> None:
    """Reconnect after a real channel failure and accept the next valid state."""
    runtime = _runtime()
    failed_websocket = MagicMock()
    failed_websocket.closed = False
    failed_websocket.send_json = AsyncMock()
    failed_websocket.close = AsyncMock()
    failed_websocket.receive = AsyncMock(
        side_effect=[
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                json.dumps(
                    [
                        "1",
                        "2",
                        "robots:robot-one",
                        "phx_reply",
                        {"status": "ok"},
                    ]
                ),
                None,
            ),
            aiohttp.WSMessage(
                aiohttp.WSMsgType.TEXT,
                json.dumps(
                    ["1", "3", "robots:robot-one", "phx_error", {}]
                ),
                None,
            ),
        ]
    )
    recovered_websocket = _WaitingWebSocket(_message("robot-one", charge=88))
    runtime._fetch_websocket_bearer = AsyncMock(return_value="Bearer safe")
    runtime._session.ws_connect = AsyncMock(
        side_effect=[failed_websocket, recovered_websocket]
    )

    with patch(
        "custom_components.vorwerk.vr7.COMPANION_RECONNECT_DELAYS",
        (0, 0, 0, 0, 0),
    ):
        runtime.start()
        try:
            for _ in range(30):
                if runtime.state.available:
                    break
                await asyncio.sleep(0)
            assert runtime.state.available
            assert runtime.state.battery_level == 88
            assert runtime._session.ws_connect.await_count == 2
        finally:
            await runtime.stop()

    failed_websocket.close.assert_awaited_once_with()
    assert recovered_websocket.closed


async def test_missing_initial_status_forces_reconnect() -> None:
    """Do not keep a channel available when its active status query is unanswered."""
    runtime = _runtime()
    runtime.process_message(_message("robot-one"))
    websocket = MagicMock()
    websocket.closed = False
    websocket.close = AsyncMock()
    websocket.receive = AsyncMock()
    runtime._fetch_websocket_bearer = AsyncMock(
        side_effect=["Bearer safe", asyncio.CancelledError]
    )
    runtime._session.ws_connect = AsyncMock(return_value=websocket)

    async def timeout(awaitable, timeout):
        awaitable.close()
        raise TimeoutError

    with (
        patch("custom_components.vorwerk.vr7.COMPANION_STATUS_TIMEOUT", 0),
        patch(
            "custom_components.vorwerk.vr7.COMPANION_RECONNECT_DELAYS",
            (0, 0, 0, 0, 0),
        ),
        patch("custom_components.vorwerk.vr7.asyncio.wait_for", timeout),
        pytest.raises(asyncio.CancelledError),
    ):
        await runtime._run()

    assert not runtime.state.available
    assert runtime._session.ws_connect.await_count == 1
    websocket.close.assert_awaited_once_with()


async def test_inactive_robot_is_probed_before_reconnect() -> None:
    """Keep an inactive robot available when an active status probe succeeds."""
    runtime = _runtime()
    raw_state = _message("robot-one", action="")
    websocket = MagicMock()
    websocket.closed = False
    websocket.send_json = AsyncMock()
    websocket.receive = AsyncMock(
        side_effect=[
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, raw_state, None),
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, raw_state, None),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ]
    )
    wait_calls = 0

    async def wait_with_probe(awaitable, timeout):
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 2:
            awaitable.close()
            raise TimeoutError
        return await awaitable

    with (
        patch("custom_components.vorwerk.vr7.COMPANION_STATUS_INTERVAL", 0),
        patch("custom_components.vorwerk.vr7.asyncio.wait_for", wait_with_probe),
    ):
        await runtime._listen(websocket)

    assert runtime.state.available
    assert runtime._connection_received_status
    assert any(
        call.args[0][3] == "last_state"
        for call in websocket.send_json.await_args_list
    )


async def test_reconnect_backoff_resets_only_after_valid_status() -> None:
    """Reset retry escalation after a valid status, not after opening a socket."""
    runtime = _runtime()
    websocket = _WaitingWebSocket(_message("robot-one"))
    websocket._messages.put_nowait(
        aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
    )
    runtime._fetch_websocket_bearer = AsyncMock(
        side_effect=[
            VorwerkVr7AuthenticationError,
            "Bearer safe",
            VorwerkVr7AuthenticationError,
        ]
    )
    runtime._session.ws_connect = AsyncMock(return_value=websocket)
    delays: list[int] = []

    async def record_delay(delay: int) -> None:
        delays.append(delay)
        if len(delays) == 3:
            runtime._stopping = True

    with patch("custom_components.vorwerk.vr7.asyncio.sleep", record_delay):
        await runtime._run()

    assert delays == [1, 1, 5]


async def test_open_socket_without_status_does_not_reset_backoff() -> None:
    """An opened socket alone must not count as a recovered robot."""
    runtime = _runtime()
    websocket = _WaitingWebSocket("ignored")
    websocket._messages = asyncio.Queue()
    websocket._messages.put_nowait(
        aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
    )
    runtime._fetch_websocket_bearer = AsyncMock(
        side_effect=[VorwerkVr7AuthenticationError, "Bearer safe"]
    )
    runtime._session.ws_connect = AsyncMock(return_value=websocket)
    delays: list[int] = []

    async def record_delay(delay: int) -> None:
        delays.append(delay)
        if len(delays) == 2:
            runtime._stopping = True

    with patch("custom_components.vorwerk.vr7.asyncio.sleep", record_delay):
        await runtime._run()

    assert delays == [1, 5]


def test_vr7_disconnect_is_isolated_and_recovery_restores_state() -> None:
    """An unavailable VR7 must not affect another and can recover in place."""
    first = _runtime("first-id")
    second = _runtime("second-id")
    first.process_message(_message("first-id", charge=20))
    second.process_message(_message("second-id", charge=90))

    first._set_unavailable()
    assert not first.state.available
    assert second.state.available
    assert second.state.battery_level == 90

    assert first.process_message(_message("first-id", charge=25))
    assert first.state.available
    assert first.state.battery_level == 25


class _WaitingWebSocket:
    """WebSocket that yields one state and then waits for cancellation."""

    def __init__(self, raw_message: str) -> None:
        self.closed = False
        self._messages: asyncio.Queue[aiohttp.WSMessage] = asyncio.Queue()
        self._messages.put_nowait(
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, raw_message, None)
        )
        self.send_json = AsyncMock()

    async def receive(self):
        return await self._messages.get()

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("entity_class", [VorwerkVr7VacuumEntity, VorwerkVr7BatterySensor])
async def test_vr7_push_entity_recovers_and_unsubscribes(entity_class) -> None:
    """Update entities through WebSocket events without polling, even after recovery."""
    runtime = _runtime()
    entity = entity_class(runtime)
    assert not entity.should_poll
    changed = asyncio.Event()
    entity.async_write_ha_state = MagicMock(side_effect=changed.set)
    first = _WaitingWebSocket(_message("robot-one", charge=73))
    second = _WaitingWebSocket(_message("robot-one", charge=44, action="docking"))
    recovery_message = second._messages.get_nowait()
    runtime._fetch_websocket_bearer = AsyncMock(return_value="Bearer safe")
    runtime._session.ws_connect = AsyncMock(side_effect=[first, second])

    await entity.async_added_to_hass()
    with patch("custom_components.vorwerk.vr7.COMPANION_RECONNECT_DELAYS", (0,)):
        runtime.start()
        try:
            await asyncio.wait_for(changed.wait(), timeout=1)
            changed.clear()
            assert entity.available
            if isinstance(entity, VorwerkVr7VacuumEntity):
                assert entity.activity is VacuumActivity.CLEANING
                assert entity.extra_state_attributes == {ATTR_STATUS: "Cleaning"}
            else:
                assert entity.native_value == 73

            first._messages.put_nowait(
                aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
            )
            await asyncio.wait_for(changed.wait(), timeout=1)
            changed.clear()
            assert not entity.available

            second._messages.put_nowait(recovery_message)
            await asyncio.wait_for(changed.wait(), timeout=1)
            assert entity.available
            assert runtime._session.ws_connect.await_count == 2
            assert first.closed
            if isinstance(entity, VorwerkVr7VacuumEntity):
                assert entity.activity is VacuumActivity.RETURNING
                assert entity.extra_state_attributes == {ATTR_STATUS: "Returning"}
            else:
                assert entity.native_value == 44
            assert entity.async_write_ha_state.call_count == 3
        finally:
            await entity.async_will_remove_from_hass()
            await runtime.stop()

    assert second.closed
    assert runtime._task is None
    assert not runtime._listeners
    entity.async_write_ha_state.reset_mock()
    runtime.process_message(_message("robot-one", charge=90))
    entity.async_write_ha_state.assert_not_called()


async def test_auth_failure_recovers_without_reload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retry a rejected Companion login and recover the same runtime."""
    runtime = _runtime()
    websocket = _WaitingWebSocket(_message("robot-one", charge=44))
    runtime._fetch_websocket_bearer = AsyncMock(
        side_effect=[VorwerkVr7AuthenticationError, "Bearer safe"]
    )
    runtime._session.ws_connect = AsyncMock(return_value=websocket)

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.vorwerk"),
        patch(
            "custom_components.vorwerk.vr7.COMPANION_RECONNECT_DELAYS",
            (0, 0, 0, 0, 0),
        ),
    ):
        runtime.start()
        try:
            for _ in range(20):
                if runtime.state.available:
                    break
                await asyncio.sleep(0)
            assert runtime.state.available
            assert runtime.state.battery_level == 44
        finally:
            await runtime.stop()

    assert runtime._fetch_websocket_bearer.await_count == 2
    assert "Vorwerk Companion authentication failed" in caplog.text
    assert "private-token" not in caplog.text
    assert "private-serial" not in caplog.text
    assert "robot-one" not in caplog.text
    assert websocket.closed


async def test_client_response_error_logs_safe_retry_details(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log only safe HTTP metadata and the next Companion retry delay."""
    version = await async_configure_version_logging(hass)
    caplog.clear()
    runtime = _runtime()
    request_info = MagicMock()
    request_info.real_url = "https://example.test/private?token=private-token"
    error = aiohttp.ClientResponseError(
        request_info,
        (),
        status=503,
        message="private response body with private-token",
        headers={"Authorization": "Bearer private-token"},
    )
    runtime._fetch_websocket_bearer = AsyncMock(
        side_effect=[error, asyncio.CancelledError]
    )

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.vorwerk"),
        patch("custom_components.vorwerk.vr7.asyncio.sleep", new=AsyncMock()),
        pytest.raises(asyncio.CancelledError),
    ):
        await runtime._run()

    assert caplog.messages == [
        (
            "Vorwerk Companion connection failed "
            f"(HTTP status 503: {HTTPStatus.SERVICE_UNAVAILABLE.phrase}); "
            f"retrying in 1 seconds [Vorwerk version: {version}]"
        )
    ]
    assert "private-token" not in caplog.text
    assert "private response body" not in caplog.text
    assert "example.test" not in caplog.text
    assert "Authorization" not in caplog.text


async def test_stop_cancels_connection_task_and_closes_websocket() -> None:
    """Unload must leave no VR7 WebSocket or reconnect task running."""
    runtime = _runtime()
    websocket = _WaitingWebSocket(_message("robot-one"))
    runtime._fetch_websocket_bearer = AsyncMock(return_value="Bearer safe")
    runtime._session.ws_connect = AsyncMock(return_value=websocket)
    runtime.start()
    for _ in range(20):
        if runtime.state.available:
            break
        await asyncio.sleep(0)

    await runtime.stop()

    assert websocket.closed
    assert runtime._task is None
