"""Validate Vorwerk release tags against the manifest version."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

RELEASE_VERSION_PATTERN = re.compile(r"\d{4}\.(?:[1-9]|1[0-2])\.(?:0|[1-9]\d*)")


def validate_release(tag: str, manifest_version: str) -> None:
    """Validate a regular release tag and its manifest version."""
    if not tag.startswith("v"):
        raise ValueError("Release tags must start with v")
    tag_version = tag.removeprefix("v")
    if RELEASE_VERSION_PATTERN.fullmatch(tag_version) is None:
        raise ValueError(
            "Release tags must use vYYYY.M.N with month 1 through 12, "
            "without development or branch metadata"
        )
    if manifest_version != tag_version:
        raise ValueError(
            f"Tag {tag_version} does not match manifest {manifest_version}"
        )


def main() -> None:
    """Validate the release selected by the GitHub Actions tag."""
    manifest = json.loads(
        Path("custom_components/vorwerk/manifest.json").read_text(encoding="utf-8")
    )
    try:
        validate_release(os.environ["RELEASE_TAG"], manifest["version"])
    except (KeyError, ValueError) as err:
        raise SystemExit(str(err)) from None


if __name__ == "__main__":
    main()
