"""Profile-scoped hooks for durable store membership, independent of format."""

from contextlib import contextmanager
from pathlib import Path

from shared.streamhouse_runtime.paths import bound_data_profile

_inventory = None


@contextmanager
def bind_store_inventory(inventory):
    global _inventory
    previous = _inventory
    _inventory = inventory
    try:
        yield
    finally:
        _inventory = previous


def _owner(path: Path):
    profile = bound_data_profile()
    if _inventory is None or profile is None:
        return None, None
    try:
        relative = path.absolute().relative_to(profile).as_posix()
    except ValueError:
        return None, None
    return _inventory, relative


def bound_inventory_for(root: Path):
    """Return the active inventory only for the exact selected profile."""
    return _inventory if root.resolve() == bound_data_profile() else None


def established_store(path: Path) -> bool:
    owner, name = _owner(path)
    return owner is not None and owner.contains(name)


@contextmanager
def publish_store(path: Path):
    owner, name = _owner(path)
    if owner is None:
        yield
    else:
        with owner.publishing(name, path):
            yield


def retire_store(path: Path) -> None:
    owner, name = _owner(path)
    if owner is not None:
        owner.retire(name)


def verify_store_inventory(path: Path) -> None:
    owner, name = _owner(path)
    if owner is not None:
        owner.verify(name)


def verify_store_reader(path: Path) -> None:
    owner, _name = _owner(path)
    if owner is not None:
        owner.verify_reader()
