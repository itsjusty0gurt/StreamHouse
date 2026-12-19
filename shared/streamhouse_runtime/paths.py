from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Lock


DATA_DIRECTORY_ENV = "STREAMHOUSE_DATA_DIR"
SMOKE_TEST_ENV = "STREAMHOUSE_SMOKE_TEST"
DATA_DIRECTORY_NAME = "Streamhouse"
_bound_profile: Path | None = None
_profile_guard = Lock()


def smoke_test_enabled() -> bool:
    return os.environ.get(SMOKE_TEST_ENV, "0") == "1"


def _local_app_data_root() -> Path:
    configured = os.environ.get("LOCALAPPDATA")
    return Path(configured) if configured else Path.home()


def user_data_root() -> Path:
    if _bound_profile is not None:
        return _bound_profile
    override = os.environ.get(DATA_DIRECTORY_ENV)
    if override:
        root = Path(override).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root
    root = _local_app_data_root() / DATA_DIRECTORY_NAME
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".write-test"
        probe.write_text("ok", encoding="ascii")
        probe.unlink()
        return root
    except OSError:
        fallback = Path(tempfile.gettempdir()) / DATA_DIRECTORY_NAME
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def bound_data_profile() -> Path | None:
    return _bound_profile


@contextmanager
def bind_data_profile(root: Path):
    """Expose the preflighted root to this process, including its workers.

    Do not communicate this via the environment: launched legacy programs
    must not inherit a path to Hub's current profile.
    """
    global _bound_profile
    with _profile_guard:
        if _bound_profile is not None:
            raise RuntimeError("A data profile is already bound in this process")
        _bound_profile = root
    try:
        yield
    finally:
        with _profile_guard:
            _bound_profile = None
