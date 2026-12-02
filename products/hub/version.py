"""Authoritative Streamhouse Hub release version metadata."""

import json
import sys
from pathlib import Path

HUB_VERSION = "0.3.0-alpha"
HUB_WINDOWS_VERSION = "0.3.0.0"
HUB_INSTALLER_BASENAME = f"StreamhouseHub-{HUB_VERSION}-Setup"

DEVELOPMENT_BUILD_RESOURCE = "hub-development-build.json"


def read_bundled_development_label() -> str | None:
    """Read display metadata before Qt startup; never use it as a release version."""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not bundle_root:
        return None
    try:
        label = json.loads(
            (Path(bundle_root) / DEVELOPMENT_BUILD_RESOURCE).read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return None
    if isinstance(label, str) and len(label) <= 150 and label.startswith("Version ") and label.isprintable():
        return label
    return None
