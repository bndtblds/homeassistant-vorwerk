"""Tests for release version validation."""
from __future__ import annotations

import pytest

from scripts.validate_release import validate_release


@pytest.mark.parametrize("version", ["2026.1.0", "2026.9.1", "2026.12.2"])
def test_regular_release_versions_are_valid(version: str) -> None:
    """Accept the established year.month.release-counter format."""
    validate_release(f"v{version}", version)


@pytest.mark.parametrize(
    "version",
    [
        "2026.0.1",
        "2026.01.1",
        "2026.13.1",
        "2026.9.01",
        "2026.9.1-dev.1+feature.test",
        "2026.9",
    ],
)
def test_invalid_release_versions_are_rejected(version: str) -> None:
    """Reject invalid months, leading zeros, and development builds."""
    with pytest.raises(ValueError, match="vYYYY.M.N"):
        validate_release(f"v{version}", version)


def test_release_tag_must_match_manifest() -> None:
    """Require the regular release tag and manifest to match exactly."""
    with pytest.raises(ValueError, match="does not match manifest"):
        validate_release("v2026.9.2", "2026.9.1")


def test_release_tag_requires_v_prefix() -> None:
    """Reject an otherwise valid release version without its tag prefix."""
    with pytest.raises(ValueError, match="start with v"):
        validate_release("2026.9.1", "2026.9.1")
