"""Version-aware logging for the Vorwerk integration."""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import VORWERK_DOMAIN

_version: str | None = None


class _VersionFilter(logging.Filter):
    """Append the manifest version to Vorwerk warnings and errors."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Add the version once without changing lower-level messages."""
        if (
            record.levelno < logging.WARNING
            or _version is None
            or getattr(record, "vorwerk_version_added", False)
        ):
            return True

        suffix = f"[Vorwerk version: {_version}]"
        message = record.getMessage()
        if message.endswith(suffix):
            record.vorwerk_version_added = True
            return True

        record.msg = f"{message} {suffix}"
        record.args = ()
        record.vorwerk_version_added = True
        return True


_VERSION_FILTER = _VersionFilter()


def get_logger(name: str) -> logging.Logger:
    """Return a Vorwerk logger with version enrichment enabled."""
    logger = logging.getLogger(name)
    if _VERSION_FILTER not in logger.filters:
        logger.addFilter(_VERSION_FILTER)
    return logger


async def async_configure_version_logging(hass: HomeAssistant) -> str:
    """Load and configure the version from Home Assistant's manifest data."""
    global _version

    integration = await async_get_integration(hass, VORWERK_DOMAIN)
    version = integration.version
    if not isinstance(version, str):
        raise TypeError("Vorwerk manifest does not define a version")
    _version = version
    return version
