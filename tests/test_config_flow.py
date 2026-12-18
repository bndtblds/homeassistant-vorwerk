"""Tests for the Vorwerk config flow."""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_CODE, CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pybotvac.exceptions import NeatoException
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests import HTTPError

from custom_components.vorwerk.config_flow import (
    ROBOT_LIST_ENDPOINT,
    VorwerkConfigFlow,
    VorwerkRobotListError,
    VorwerkRobotListResponseError,
    VorwerkSession,
    VorwerkTokenExchangeError,
    VorwerkTokenResponseError,
)
from custom_components.vorwerk.const import (
    VORWERK_CLIENT_ID,
    VORWERK_DOMAIN,
    VORWERK_ROBOTS,
    VORWERK_VR7_ROBOTS,
)
from custom_components.vorwerk.log import async_configure_version_logging


async def test_user_step(hass: HomeAssistant) -> None:
    """Test the initial user form."""
    result = await hass.config_entries.flow.async_init(
        VORWERK_DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_email_normalization_and_otp(hass: HomeAssistant) -> None:
    """Test normalized unique ID and one-time OTP sending."""
    with patch(
        "custom_components.vorwerk.config_flow.VorwerkSession.send_email_otp"
    ) as send_otp:
        result = await hass.config_entries.flow.async_init(
            VORWERK_DOMAIN,
            context={"source": SOURCE_USER},
            data={CONF_EMAIL: "  Owner@Example.COM "},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "code"
    send_otp.assert_called_once_with("owner@example.com")
    progress = hass.config_entries.flow.async_progress_by_handler(VORWERK_DOMAIN)
    assert progress[0]["context"]["unique_id"] == "owner@example.com"


async def test_already_configured_email(hass: HomeAssistant) -> None:
    """Test aborting a duplicate normalized email."""
    MockConfigEntry(
        domain=VORWERK_DOMAIN,
        unique_id="owner@example.com",
        title="owner@example.com",
        data={},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        VORWERK_DOMAIN,
        context={"source": SOURCE_USER},
        data={CONF_EMAIL: "OWNER@example.com"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_invalid_code_does_not_resend_otp(hass: HomeAssistant) -> None:
    """Test authentication failure without sending another OTP."""
    with (
        patch(
            "custom_components.vorwerk.config_flow.VorwerkSession.send_email_otp"
        ) as send_otp,
        patch(
            "custom_components.vorwerk.config_flow.VorwerkConfigFlow._fetch_robots",
            side_effect=VorwerkTokenExchangeError,
        ),
    ):
        code_form = await hass.config_entries.flow.async_init(
            VORWERK_DOMAIN,
            context={"source": SOURCE_USER},
            data={CONF_EMAIL: "owner@example.com"},
        )
        result = await hass.config_entries.flow.async_configure(
            code_form["flow_id"],
            {CONF_CODE: "bad-code"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": "invalid_auth"}
    send_otp.assert_called_once_with("owner@example.com")


async def test_successful_login_with_multiple_robots(hass: HomeAssistant) -> None:
    """Test successful login and preservation of robot data."""
    robots = [
        {
            "name": "Upstairs",
            "serial": "VR300-1234",
            "secret": "secret-one",
            "traits": ["maps"],
            "endpoint": "https://one.invalid",
        },
        {
            "name": "Downstairs",
            "serial": "VR200-5678",
            "secret": "secret-two",
            "traits": [],
            "endpoint": "https://two.invalid",
        },
    ]
    vr7_robots = [
        {
            "id": "orbital-id",
            "name": "Living room",
            "serial": "VR7-1234",
            "model": "VR7",
            "firmware": "1.2.3",
            "vendor": "Vorwerk",
        }
    ]
    with (
        patch(
            "custom_components.vorwerk.config_flow.VorwerkSession.send_email_otp"
        ),
        patch(
            "custom_components.vorwerk.config_flow.VorwerkConfigFlow._fetch_robots",
            return_value=(robots, vr7_robots),
        ) as fetch_robots,
        # Entry setup is outside this flow test and would contact the fake robots.
        patch("custom_components.vorwerk.async_setup_entry", return_value=False),
    ):
        code_form = await hass.config_entries.flow.async_init(
            VORWERK_DOMAIN,
            context={"source": SOURCE_USER},
            data={CONF_EMAIL: "owner@example.com"},
        )
        result = await hass.config_entries.flow.async_configure(
            code_form["flow_id"],
            {CONF_CODE: " 123456 "},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "owner@example.com"
    assert result["data"] == {
        CONF_EMAIL: "owner@example.com",
        VORWERK_ROBOTS: robots,
        VORWERK_VR7_ROBOTS: vr7_robots,
    }
    fetch_robots.assert_called_once_with("owner@example.com", "123456")


def test_fetch_robots_maps_cloud_response() -> None:
    """Test conversion of Vorwerk cloud robot data."""
    from custom_components.vorwerk.config_flow import VorwerkConfigFlow

    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.id_token = "stored-only-for-vr7"
    flow._session.fetch_robot_list.return_value = [
        {
            "name": "Upstairs",
            "serial": "VR300-1234",
            "secret": "secret",
            "traits": ["maps"],
            "endpoint": "https://example.invalid",
        }
    ]
    with patch(
        "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
        return_value=[],
    ):
        assert flow._fetch_robots("owner@example.com", "123456") == (
            [
                {
                    "name": "Upstairs",
                    "serial": "VR300-1234",
                    "secret": "secret",
                    "traits": ["maps"],
                    "endpoint": "https://example.invalid",
                }
            ],
            [],
        )
    flow._session.fetch_token_passwordless.assert_called_once_with(
        "owner@example.com", "123456"
    )
    assert flow._vr7_id_token is None
    flow._session.validate_token.assert_called_once_with()
    flow._session.fetch_robot_list.assert_called_once_with()


def _robot_payload() -> dict[str, object]:
    """Return a representative robot-list item."""
    return {
        "name": "Upstairs",
        "serial": "VR300-1234",
        "secret_key": "secret",
        "traits": ["maps"],
        "nucleo_url": "https://example.invalid",
    }


@pytest.mark.parametrize("traits", [None, [], ["maps", "schedule"]])
def test_robot_traits_missing_or_valid(traits: list | None) -> None:
    """Default omitted traits and preserve valid lists."""
    robot = _robot_payload()
    if traits is None:
        del robot["traits"]
    else:
        robot["traits"] = traits
    response = MagicMock()
    response.json.return_value = [robot]

    robots = VorwerkSession._validate_robot_list_response(response)

    assert robots == [
        {
            "name": robot["name"],
            "serial": robot["serial"],
            "secret": robot["secret_key"],
            "traits": [] if traits is None else traits,
            "endpoint": robot["nucleo_url"],
        }
    ]
    if traits is not None:
        assert robots[0]["traits"] is traits


@pytest.mark.parametrize("traits", [None, "maps", {}, 0, False])
def test_explicit_invalid_robot_traits_are_rejected(
    traits: object
) -> None:
    """An explicitly invalid traits value must not default to an empty list."""
    robot = {**_robot_payload(), "traits": traits}
    response = MagicMock()
    response.json.return_value = [robot]

    with pytest.raises(VorwerkRobotListResponseError):
        VorwerkSession._validate_robot_list_response(response)


@pytest.mark.parametrize("field", ["name", "serial", "secret_key", "nucleo_url"])
@pytest.mark.parametrize("missing", [True, False])
def test_missing_traits_do_not_relax_other_robot_validation(
    field: str, missing: bool
) -> None:
    """Other fields remain required and type-checked when traits are omitted."""
    robot = _robot_payload()
    del robot["traits"]
    if missing:
        del robot[field]
    else:
        robot[field] = None
    response = MagicMock()
    response.json.return_value = [robot]

    with pytest.raises(VorwerkRobotListResponseError):
        VorwerkSession._validate_robot_list_response(response)


async def test_setup_multiple_robots_without_traits(hass: HomeAssistant) -> None:
    """Set up two robots from raw cloud data through device and entity creation."""
    cloud_robots = []
    robots = []
    for name, serial in (("Upstairs", "VR200-1234"), ("Downstairs", "VR200-5678")):
        payload = {**_robot_payload(), "name": name, "serial": serial}
        del payload["traits"]
        cloud_robots.append(payload)
        robot = MagicMock()
        robot.name = name
        robot.serial = serial
        robot.state = {"state": 1, "details": {"charge": 80, "isDocked": True}}
        robot.get_general_info.return_value.json.return_value = {
            "data": {"model": "VR200", "firmware": "test"}
        }
        robots.append(robot)
    response = MagicMock()
    response.json.return_value = cloud_robots

    def exchange_token(session: VorwerkSession, email: str, code: str) -> None:
        session._token = {"id_token": "test-token"}

    with (
        patch.object(VorwerkSession, "send_email_otp"),
        patch.object(VorwerkSession, "fetch_token_passwordless", exchange_token),
        patch.object(VorwerkSession, "get", return_value=response) as get,
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            return_value=[],
        ),
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=robots),
        ) as create_robots,
    ):
        form = await hass.config_entries.flow.async_init(
            VORWERK_DOMAIN,
            context={"source": SOURCE_USER},
            data={CONF_EMAIL: "owner@example.com"},
        )
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], {CONF_CODE: "123456"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert [robot["traits"] for robot in entry.data[VORWERK_ROBOTS]] == [[], []]
    assert entry.data[VORWERK_VR7_ROBOTS] == []
    assert len(entry.runtime_data.robots) == 2
    get.assert_called_once_with(ROBOT_LIST_ENDPOINT)
    create_robots.assert_awaited_once_with(hass, entry.data[VORWERK_ROBOTS])
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(devices) == 2
    assert len(entities) == 6
    for device in devices:
        device_entities = [
            entity for entity in entities if entity.device_id == device.id
        ]
        assert {entity.domain for entity in device_entities} == {
            "vacuum", "sensor", "switch"
        }
        vacuum = next(entity for entity in device_entities if entity.domain == "vacuum")
        assert hass.states.get(vacuum.entity_id).state == "docked"
    assert await hass.config_entries.async_unload(entry.entry_id)


def _http_neato_error(status_code: int) -> NeatoException:
    """Return a pybotvac error with a chained HTTP status."""
    http_error = HTTPError(response=MagicMock(status_code=status_code))
    error = NeatoException("private response")
    error.__cause__ = http_error
    return error


@pytest.mark.parametrize("token", [None, {}, {"id_token": None}, {"id_token": ""}])
def test_token_response_is_validated(token: object) -> None:
    """Test that only a non-empty ID token can be used for robot requests."""
    session = VorwerkSession()
    session._token = token

    with pytest.raises(VorwerkTokenResponseError):
        session.validate_token()


def test_valid_id_token_is_accepted() -> None:
    """Test the token type used by pybotvac's Auth0Bearer header."""
    session = VorwerkSession()
    session._token = {"id_token": "not-a-real-token", "access_token": "unused"}

    session.validate_token()


def test_session_uses_current_mykobold_client() -> None:
    """Test the MyKobold client while preserving pybotvac authentication settings."""
    session = VorwerkSession()

    assert VORWERK_CLIENT_ID == "FPSBig7ePFvAE6q99cEDROM8gYUTygkD"
    assert session._client_id == VORWERK_CLIENT_ID
    assert session.vendor.scope == [
        "openid",
        "email",
        "profile",
        "read:current_user",
        "offline_access",
    ]
    assert session.vendor.audience == "https://mykobold.eu.auth0.com/userinfo"


def test_session_keeps_id_token_auth0_bearer_header() -> None:
    """Test that Beehive requests keep pybotvac's existing authentication."""
    session = VorwerkSession()
    session._token = {"id_token": "id-token", "access_token": "access-token"}
    response = MagicMock()

    with patch("pybotvac.session.requests.get", return_value=response) as get:
        session.get(ROBOT_LIST_ENDPOINT)

    get.assert_called_once_with(
        "https://beehive.ksecosys.com/users/me/robots",
        headers={
            "Accept": "application/vnd.neato.beehive.v1+json",
            "Authorization": "Auth0Bearer id-token",
        },
        timeout=10,
    )


@pytest.mark.parametrize("status_code", [401, 403, 503])
async def test_robot_list_errors_do_not_request_another_endpoint(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    status_code: int,
) -> None:
    """Even an HTTP 401 must fail without trying another endpoint."""
    version = await async_configure_version_logging(hass)
    caplog.clear()
    session = VorwerkSession()

    with (
        caplog.at_level(
            logging.DEBUG, logger="custom_components.vorwerk.config_flow"
        ),
        patch.object(session, "get", side_effect=_http_neato_error(status_code)) as get,
        pytest.raises(NeatoException),
    ):
        session.fetch_robot_list()

    get.assert_called_once_with("users/me/robots")
    warning = next(record for record in caplog.records if record.levelno == logging.WARNING)
    assert warning.message == (
        f"Vorwerk robot list request failed (NeatoException, HTTP status {status_code}) "
        f"[Vorwerk version: {version}]"
    )
    assert "private response" not in caplog.text


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"robots": [_robot_payload()]},
        ["not-a-robot"],
        [{"name": "Missing fields"}],
        None,
    ],
)
def test_robot_list_response_is_validated(payload: object) -> None:
    """Reject invalid list shapes, including the removed dashboard layout."""
    session = VorwerkSession()
    response = MagicMock()
    response.json.return_value = payload

    with (
        patch.object(session, "get", return_value=response),
        pytest.raises(VorwerkRobotListResponseError),
    ):
        session.fetch_robot_list()


def test_token_and_robot_list_failures_are_logged_separately(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test privacy-safe diagnostics for the two authentication phases."""
    from custom_components.vorwerk.config_flow import VorwerkConfigFlow

    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.fetch_robot_list.side_effect = _http_neato_error(503)

    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk.config_flow"),
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            side_effect=HTTPError(response=MagicMock(status_code=503)),
        ),
        pytest.raises(VorwerkRobotListError),
    ):
        flow._fetch_robots("owner@example.com", "123456")

    assert "Finished Vorwerk OTP token exchange" in caplog.text
    assert "owner@example.com" not in caplog.text
    assert "123456" not in caplog.text
    assert "private response" not in caplog.text


@pytest.mark.parametrize(
    ("phase", "expected_error"),
    [
        ("otp", "cannot_connect"),
        ("token", "invalid_auth"),
        ("missing_token", "invalid_auth"),
        ("list", "robot_list_unavailable"),
        ("invalid_list", "invalid_robot_list"),
        ("invalid_json", "invalid_robot_list"),
    ],
)
async def test_login_failures_are_safe_and_recoverable(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture,
    phase: str, expected_error: str,
) -> None:
    """Exercise real flow error mapping without logging credentials or responses."""
    private = "owner-private@example.invalid secret-private token-private otp-private"
    response = MagicMock()
    response.json.return_value = ["private-invalid-robot"] if phase == "invalid_list" else []
    if phase == "invalid_json":
        response.json.side_effect = ValueError(private)

    def exchange(session: VorwerkSession, email: str, code: str) -> None:
        if phase == "token":
            raise HTTPError(private, response=MagicMock(status_code=403))
        session._token = {} if phase == "missing_token" else {"id_token": private}

    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk"),
        patch.object(
            VorwerkSession, "send_email_otp",
            side_effect=HTTPError(private) if phase == "otp" else None,
        ) as send_otp,
        patch.object(VorwerkSession, "fetch_token_passwordless", exchange),
        patch.object(
            VorwerkSession, "get", return_value=response,
            side_effect=_http_neato_error(401) if phase == "list" else None,
        ) as get,
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            return_value=[],
            side_effect=(
                HTTPError(response=MagicMock(status_code=503))
                if phase in ("list", "invalid_list", "invalid_json")
                else None
            ),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            VORWERK_DOMAIN, context={"source": SOURCE_USER},
            data={CONF_EMAIL: "owner-private@example.invalid"},
        )
        if phase != "otp":
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_CODE: "otp-private"}
            )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": expected_error}
    send_otp.assert_called_once()
    if phase in ("list", "invalid_list", "invalid_json"):
        get.assert_called_once_with(ROBOT_LIST_ENDPOINT)
    else:
        get.assert_not_called()
    for value in private.split() + ["private-invalid-robot", "private response"]:
        assert value not in caplog.text


def test_successful_login_logs_operations_without_token_metadata(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep useful timing logs without parsing or logging any token contents."""
    flow = VorwerkConfigFlow()
    response = MagicMock()
    response.json.return_value = [_robot_payload()]
    flow._session._token = {
        "id_token": "private-id-token",
        "access_token": "private-access-token",
        "scope": "private-scope",
        "expires_in": 987654,
    }
    with (
        caplog.at_level(logging.DEBUG, logger="custom_components.vorwerk"),
        patch.object(flow._session, "fetch_token_passwordless"),
        patch.object(flow._session, "get", return_value=response) as get,
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            return_value=[],
        ),
    ):
        assert flow._fetch_robots("private-email", "private-otp")[0][0]["traits"] == ["maps"]
    get.assert_called_once_with(ROBOT_LIST_ENDPOINT)
    assert "Finished Vorwerk OTP token exchange" in caplog.text
    assert "Finished Vorwerk robot list validation" in caplog.text
    for private in (
        "private-id-token", "private-access-token", "private-scope", "987654",
        "private-email", "private-otp", "VR300-1234", "secret", "Upstairs",
    ):
        assert private not in caplog.text
