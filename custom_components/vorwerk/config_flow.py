"""Config flow for the Vorwerk Kobold integration."""
from __future__ import annotations

from typing import Any

import pybotvac
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_CODE, CONF_EMAIL
from homeassistant.data_entry_flow import FlowResult
from pybotvac.exceptions import NeatoException
from requests import RequestException

from .const import (
    VORWERK_CLIENT_ID,
    VORWERK_DOMAIN,
    VORWERK_ROBOT_ENDPOINT,
    VORWERK_ROBOT_NAME,
    VORWERK_ROBOT_SECRET,
    VORWERK_ROBOT_SERIAL,
    VORWERK_ROBOT_TRAITS,
    VORWERK_ROBOTS,
    VORWERK_VR7_ID_TOKEN,
    VORWERK_VR7_ROBOTS,
)
from .diagnostics import timed_cloud_call
from .log import async_configure_version_logging, get_logger
from .vr7 import VorwerkVr7DiscoveryClient, VorwerkVr7RobotListResponseError

_LOGGER = get_logger(__name__)

DOCUMENTATION_URL = "https://github.com/bndtblds/homeassistant-vorwerk"

STEP_USER_SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): str})
STEP_CODE_SCHEMA = vol.Schema({vol.Required(CONF_CODE): str})

ROBOT_LIST_ENDPOINT = "users/me/robots"


class VorwerkTokenExchangeError(Exception):
    """Raised when an OTP cannot be exchanged for a token."""


class VorwerkTokenResponseError(Exception):
    """Raised when an OTP response does not contain a usable ID token."""


class VorwerkRobotListError(Exception):
    """Raised when the robot list cannot be retrieved."""


class VorwerkRobotListResponseError(Exception):
    """Raised when a robot-list response has an unexpected structure."""


class VorwerkConfigFlow(config_entries.ConfigFlow, domain=VORWERK_DOMAIN):
    """Handle a config flow for Vorwerk."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._email: str | None = None
        self._session = VorwerkSession()
        self._vr7_id_token: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        await async_configure_version_logging(self.hass)
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip().lower()
            await self.async_set_unique_id(self._email)
            self._abort_if_unique_id_configured()
            return await self.async_step_code()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            description_placeholders={"docs_url": DOCUMENTATION_URL},
        )

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the OTP code step."""
        await async_configure_version_logging(self.hass)
        assert self._email is not None

        errors: dict[str, str] = {}
        if user_input is None:
            try:
                await self.hass.async_add_executor_job(
                    self._send_email_otp,
                    self._email,
                )
            except (RequestException, NeatoException):
                errors["base"] = "cannot_connect"
        else:
            code = user_input[CONF_CODE].strip()
            try:
                robots, vr7_robots = await self.hass.async_add_executor_job(
                    self._fetch_robots,
                    self._email,
                    code,
                )
            except VorwerkTokenExchangeError:
                errors["base"] = "invalid_auth"
            except VorwerkRobotListError:
                errors["base"] = "robot_list_unavailable"
            except VorwerkRobotListResponseError:
                errors["base"] = "invalid_robot_list"
            else:
                entry_data: dict[str, Any] = {
                    CONF_EMAIL: self._email,
                    VORWERK_ROBOTS: robots,
                    VORWERK_VR7_ROBOTS: vr7_robots,
                }
                id_token = self._vr7_id_token
                if vr7_robots and isinstance(id_token, str) and id_token:
                    entry_data[VORWERK_VR7_ID_TOKEN] = id_token
                return self.async_create_entry(
                    title=self._email,
                    data=entry_data,
                )

        return self.async_show_form(
            step_id="code",
            data_schema=STEP_CODE_SCHEMA,
            description_placeholders={"docs_url": DOCUMENTATION_URL},
            errors=errors,
        )

    def _fetch_robots(
        self, email: str, code: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Fetch Beehive and Orbital robots independently after one login."""
        try:
            timed_cloud_call(
                _LOGGER,
                "OTP token exchange",
                self._session.fetch_token_passwordless,
                email,
                code,
            )
            timed_cloud_call(
                _LOGGER,
                "OTP token validation",
                self._session.validate_token,
            )
        except (RequestException, NeatoException, VorwerkTokenResponseError):
            raise VorwerkTokenExchangeError from None

        beehive_robots: list[dict[str, Any]] = []
        vr7_robots: list[dict[str, str]] = []
        beehive_error: Exception | None = None
        orbital_error: Exception | None = None

        try:
            beehive_robots = self._session.fetch_robot_list()
        except (
            NeatoException,
            RequestException,
            VorwerkRobotListResponseError,
        ) as err:
            beehive_error = err

        try:
            vr7_robots = VorwerkVr7DiscoveryClient(
                self._session.id_token
            ).fetch_robot_list()
        except (RequestException, VorwerkVr7RobotListResponseError) as err:
            orbital_error = err

        discovery_errors = tuple(
            error for error in (beehive_error, orbital_error) if error is not None
        )
        if discovery_errors and not (beehive_robots or vr7_robots):
            if any(
                isinstance(
                    error,
                    (VorwerkRobotListResponseError, VorwerkVr7RobotListResponseError),
                )
                for error in discovery_errors
            ):
                raise VorwerkRobotListResponseError from None
            raise VorwerkRobotListError from None

        self._vr7_id_token = self._session.id_token if vr7_robots else None
        return beehive_robots, vr7_robots

    def _send_email_otp(self, email: str) -> None:
        """Request an OTP with safe diagnostics."""
        timed_cloud_call(
            _LOGGER,
            "OTP email request",
            self._session.send_email_otp,
            email,
        )


class VorwerkSession(pybotvac.PasswordlessSession):
    """Passwordless pybotvac session for Vorwerk cloud login."""

    def __init__(self) -> None:
        """Initialize the Vorwerk session."""
        super().__init__(client_id=VORWERK_CLIENT_ID, vendor=pybotvac.Vorwerk())

    def validate_token(self) -> None:
        """Validate the token type required by the Vorwerk robot API."""
        if not isinstance(self._token, dict):
            raise VorwerkTokenResponseError
        id_token = self._token.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise VorwerkTokenResponseError

    @property
    def id_token(self) -> str:
        """Return the validated ID token for both cloud APIs."""
        self.validate_token()
        return self._token["id_token"]

    def fetch_robot_list(self) -> list[dict[str, Any]]:
        """Fetch and validate robots from the supported robot-list endpoint."""
        response = timed_cloud_call(
            _LOGGER,
            "robot list request",
            self.get,
            ROBOT_LIST_ENDPOINT,
        )
        return timed_cloud_call(
            _LOGGER,
            "robot list validation",
            self._validate_robot_list_response,
            response,
        )

    @staticmethod
    def _validate_robot_list_response(response: Any) -> list[dict[str, Any]]:
        """Validate the robot list and map stored robot data."""
        try:
            cloud_robots = response.json()
        except (TypeError, ValueError):
            raise VorwerkRobotListResponseError from None

        if not isinstance(cloud_robots, list):
            raise VorwerkRobotListResponseError

        robots: list[dict[str, Any]] = []
        for robot in cloud_robots:
            if not isinstance(robot, dict):
                raise VorwerkRobotListResponseError
            try:
                name = robot["name"]
                serial = robot["serial"]
                secret = robot["secret_key"]
                traits = robot.get("traits", [])
                robot_endpoint = robot["nucleo_url"]
            except KeyError:
                raise VorwerkRobotListResponseError from None

            if not (
                isinstance(name, str)
                and isinstance(serial, str)
                and isinstance(secret, str)
                and isinstance(traits, list)
                and isinstance(robot_endpoint, str)
            ):
                raise VorwerkRobotListResponseError

            robots.append(
                {
                    VORWERK_ROBOT_NAME: name,
                    VORWERK_ROBOT_SERIAL: serial,
                    VORWERK_ROBOT_SECRET: secret,
                    VORWERK_ROBOT_TRAITS: traits,
                    VORWERK_ROBOT_ENDPOINT: robot_endpoint,
                }
            )

        return robots
