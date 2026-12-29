"""Frozen acceptance driver; never bundled into or called by the Hub executable."""

import os
import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from products.hub.core import profile_migration
from products.hub.hub_main import main


def run() -> int:
    operation, sandbox, namespace = sys.argv[1:]
    local = Path(sandbox).resolve()
    if (not local.is_dir() or not namespace.startswith("StreamhouseMigrationTest-")
        or not (local / ".disposable-profile-fixture").is_file()):
        return 83
    os.environ["LOCALAPPDATA"] = str(local)
    os.environ.pop("STREAMHOUSE_DATA_DIR", None)
    consider = profile_migration.ProfileMigration.consider_default_import

    def drive(self, legacy, **kwargs):
        return consider(self, legacy, read_native_preferences=lambda: QSettings(namespace, "Streamhouse Hub"), **kwargs)

    profile_migration.ProfileMigration.consider_default_import = drive
    write = profile_migration.ProfileMigration._write_receipt

    def interrupt(self, value):
        if operation == "activated" and value["state"] == "complete":
            os._exit(73)
        write(self, value)
        if operation == "pending" and value["state"] == "pending":
            os._exit(73)

    profile_migration.ProfileMigration._write_receipt = interrupt
    return main(runner=lambda _: None, notice=print)


if __name__ == "__main__":
    sys.exit(run())
