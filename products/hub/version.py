"""Authoritative Streamhouse Hub release version metadata."""

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HUB_VERSION = "0.3.0-alpha"
HUB_WINDOWS_VERSION = "0.3.0.0"
HUB_INSTALLER_BASENAME = f"StreamhouseHub-{HUB_VERSION}-Setup"

DEVELOPMENT_BUILD_RESOURCE = "hub-development-build.json"


@dataclass(frozen=True, slots=True)
class DevelopmentBuild:
    label: str
    source_commit: str | None = None


def read_bundled_development_build() -> DevelopmentBuild | None:
    """Read packaged display and diagnostic metadata, not the release version."""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not bundle_root:
        return None
    try:
        metadata = json.loads(
            (Path(bundle_root) / DEVELOPMENT_BUILD_RESOURCE).read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(metadata, dict):
        return None
    label = metadata.get("label")
    if not (
        isinstance(label, str) and len(label) <= 150
        and label.startswith("Version ") and label.isprintable()
    ):
        return None
    commit = metadata.get("source_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        commit = None
    return DevelopmentBuild(label, commit)
