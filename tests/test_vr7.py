"""Tests for separate VR7 discovery through Orbital."""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests import HTTPError

from custom_components.vorwerk.config_flow import (
    VorwerkConfigFlow,
    VorwerkRobotListError,
)
from custom_components.vorwerk.const import (
    VORWERK_DOMAIN,
    VORWERK_ROBOTS,
    VORWERK_VR7_ROBOT_FIRMWARE,
    VORWERK_VR7_ROBOT_ID,
    VORWERK_VR7_ROBOT_MODEL,
    VORWERK_VR7_ROBOT_NAME,
    VORWERK_VR7_ROBOT_SERIAL,
    VORWERK_VR7_ROBOT_VENDOR,
    VORWERK_VR7_ROBOTS,
)
from custom_components.vorwerk.vr7 import (
    ORBITAL_ACCEPT,
    ORBITAL_ROBOT_LIST_URL,
    ORBITAL_TIMEOUT,
    VorwerkVr7DiscoveryClient,
    VorwerkVr7RobotListResponseError,
)


def _vr7_robot() -> dict[str, str]:
    """Return stored metadata for one discovered VR7."""
    return {
        VORWERK_VR7_ROBOT_ID: "orbital-id",
        VORWERK_VR7_ROBOT_NAME: "Living room",
        VORWERK_VR7_ROBOT_SERIAL: "VR7-1234",
        VORWERK_VR7_ROBOT_MODEL: "VR7",
        VORWERK_VR7_ROBOT_FIRMWARE: "1.2.3",
        VORWERK_VR7_ROBOT_VENDOR: "Vorwerk",
    }


def test_orbital_uses_shared_token_and_maps_devices() -> None:
    """Use the same Auth0Bearer form and retain only device metadata."""
    response = MagicMock()
    response.json.return_value = [
        {
            "id": "orbital-id",
            "name": "Living room",
            "serial": "VR7-1234",
            "model_name": "VR7",
            "firmware": "1.2.3",
            "vendor": "Vorwerk",
            "mac_address": "private",
            "user_id": "private",
        }
    ]

    with patch(
        "custom_components.vorwerk.vr7.requests.get", return_value=response
    ) as get:
        robots = VorwerkVr7DiscoveryClient("shared-id-token").fetch_robot_list()

    assert robots == [_vr7_robot()]
    get.assert_called_once_with(
        ORBITAL_ROBOT_LIST_URL,
        headers={
            "Accept": ORBITAL_ACCEPT,
            "Authorization": "Auth0Bearer shared-id-token",
        },
        timeout=ORBITAL_TIMEOUT,
    )
    response.raise_for_status.assert_called_once_with()


def test_empty_orbital_list_is_successful() -> None:
    """Keep a successful empty list distinct from an API failure."""
    response = MagicMock()
    response.json.return_value = []

    with patch("custom_components.vorwerk.vr7.requests.get", return_value=response):
        assert VorwerkVr7DiscoveryClient("id-token").fetch_robot_list() == []

    response.raise_for_status.assert_called_once_with()


def test_missing_model_is_not_guessed() -> None:
    """Display a model only when Orbital supplies a reliable value."""
    response = MagicMock()
    response.json.return_value = [{"id": "orbital-id", "name": "Living room"}]

    robots = VorwerkVr7DiscoveryClient._validate_robot_list_response(response)

    assert robots[0][VORWERK_VR7_ROBOT_MODEL] == ""


@pytest.mark.parametrize("payload", [{}, None, ["invalid"], [{"name": "VR7"}]])
def test_invalid_orbital_response_is_not_an_empty_list(payload: object) -> None:
    """Reject invalid responses instead of treating them as no devices."""
    response = MagicMock()
    response.json.return_value = payload

    with pytest.raises(VorwerkVr7RobotListResponseError):
        VorwerkVr7DiscoveryClient._validate_robot_list_response(response)


def test_beehive_failure_does_not_block_orbital(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return VR7 devices when only the legacy API is unavailable."""
    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.id_token = "vr7-account-token"
    flow._session.fetch_robot_list.side_effect = HTTPError(
        response=MagicMock(status_code=503)
    )

    with (
        caplog.at_level(logging.WARNING, logger="custom_components.vorwerk"),
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            return_value=[_vr7_robot()],
        ),
    ):
        assert flow._fetch_robots("owner@example.com", "123456") == (
            [],
            [_vr7_robot()],
        )
    assert flow._vr7_id_token == "vr7-account-token"


def test_orbital_failure_does_not_replace_beehive_devices() -> None:
    """Return legacy devices when only Orbital is unavailable."""
    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    legacy = [{"serial": "VR300-1234"}]
    flow._session.fetch_robot_list.return_value = legacy

    with patch(
        "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
        side_effect=HTTPError(response=MagicMock(status_code=503)),
    ):
        assert flow._fetch_robots("owner@example.com", "123456") == (legacy, [])


def test_beehive_failure_and_empty_orbital_list_stop_setup() -> None:
    """Do not create an empty entry after a Beehive failure."""
    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.fetch_robot_list.side_effect = HTTPError(
        response=MagicMock(status_code=503)
    )

    with (
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            return_value=[],
        ),
        pytest.raises(VorwerkRobotListError),
    ):
        flow._fetch_robots("owner@example.com", "123456")


def test_orbital_failure_and_empty_beehive_list_stop_setup() -> None:
    """Do not create an empty entry after an Orbital failure."""
    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.fetch_robot_list.return_value = []

    with (
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            side_effect=HTTPError(response=MagicMock(status_code=503)),
        ),
        pytest.raises(VorwerkRobotListError),
    ):
        flow._fetch_robots("owner@example.com", "123456")


def test_both_api_failures_stop_setup() -> None:
    """Fail setup only when neither device API can be queried."""
    flow = VorwerkConfigFlow()
    flow._session = MagicMock()
    flow._session.fetch_robot_list.side_effect = HTTPError(
        response=MagicMock(status_code=503)
    )

    with (
        patch(
            "custom_components.vorwerk.config_flow.VorwerkVr7DiscoveryClient.fetch_robot_list",
            side_effect=HTTPError(response=MagicMock(status_code=503)),
        ),
        pytest.raises(VorwerkRobotListError),
    ):
        flow._fetch_robots("owner@example.com", "123456")


async def test_vr7_device_is_registered_without_entities(
    hass: HomeAssistant,
) -> None:
    """Register a discovered VR7 without changing legacy entities."""
    entry = MockConfigEntry(
        domain=VORWERK_DOMAIN,
        unique_id="owner@example.com",
        title="owner@example.com",
        data={
            CONF_EMAIL: "owner@example.com",
            VORWERK_ROBOTS: [],
            VORWERK_VR7_ROBOTS: [_vr7_robot()],
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.vorwerk._async_create_robots",
            new=AsyncMock(return_value=[]),
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new=AsyncMock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].identifiers == {(VORWERK_DOMAIN, "vr7_orbital-id")}
    assert devices[0].manufacturer == "Vorwerk"
    assert devices[0].model == "VR7"
    assert devices[0].name == "Living room"
    assert devices[0].sw_version == "1.2.3"
