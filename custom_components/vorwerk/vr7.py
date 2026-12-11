"""Orbital device discovery for newer Vorwerk robots.

The Orbital API details were verified with help from @jmzg93, the original
developer of the Kobold VR7 Home Assistant integration.
"""
from __future__ import annotations

import logging
from typing import Any

import requests

from .const import (
    VORWERK_VR7_ROBOT_FIRMWARE,
    VORWERK_VR7_ROBOT_ID,
    VORWERK_VR7_ROBOT_MODEL,
    VORWERK_VR7_ROBOT_NAME,
    VORWERK_VR7_ROBOT_SERIAL,
    VORWERK_VR7_ROBOT_VENDOR,
)
from .diagnostics import timed_cloud_call

_LOGGER = logging.getLogger(__name__)

ORBITAL_ROBOT_LIST_URL = "https://orbital.ksecosys.com/users/me/robots"
ORBITAL_ACCEPT = "application/vnd.neato.orbital-http.v1+json"
ORBITAL_TIMEOUT = 10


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
                VORWERK_VR7_ROBOT_MODEL: robot.get("model_name", "VR7"),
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
