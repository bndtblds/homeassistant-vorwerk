"""Tests for manifest-version logging."""
from __future__ import annotations

import logging

import pytest
from homeassistant.core import HomeAssistant

from custom_components.vorwerk.log import (
    async_configure_version_logging,
    get_logger,
)

LOGGER_NAMES = (
    "custom_components.vorwerk",
    "custom_components.vorwerk.config_flow",
    "custom_components.vorwerk.coordinator",
    "custom_components.vorwerk.entity",
    "custom_components.vorwerk.vacuum",
    "custom_components.vorwerk.vr7",
)


@pytest.mark.parametrize("logger_name", LOGGER_NAMES)
@pytest.mark.parametrize("level", [logging.WARNING, logging.ERROR, logging.CRITICAL])
async def test_warning_and_higher_include_manifest_version_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    logger_name: str,
    level: int,
) -> None:
    """Append the loaded manifest version once on every Vorwerk logger."""
    version = await async_configure_version_logging(hass)
    caplog.clear()
    logger = get_logger(logger_name)
    get_logger(logger_name)

    with caplog.at_level(level, logger=logger_name):
        logger.log(level, "Example failure %s", "detail")

    assert caplog.messages == [
        f"Example failure detail [Vorwerk version: {version}]"
    ]
    assert caplog.messages[0].count("[Vorwerk version:") == 1


@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO])
async def test_lower_log_levels_remain_unchanged(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    level: int,
) -> None:
    """Do not alter DEBUG or INFO messages."""
    await async_configure_version_logging(hass)
    caplog.clear()
    logger = get_logger("custom_components.vorwerk.vr7")

    with caplog.at_level(level, logger=logger.name):
        logger.log(level, "Unchanged message %s", "detail")

    assert caplog.messages == ["Unchanged message detail"]


async def test_existing_version_suffix_is_not_duplicated(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep an already versioned warning at one suffix."""
    version = await async_configure_version_logging(hass)
    caplog.clear()
    logger = get_logger("custom_components.vorwerk")
    message = f"Existing failure [Vorwerk version: {version}]"

    with caplog.at_level(logging.WARNING, logger=logger.name):
        logger.warning(message)

    assert caplog.messages == [message]
    assert caplog.messages[0].count("[Vorwerk version:") == 1
