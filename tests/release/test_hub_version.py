from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from products.hub.version import (
    DEVELOPMENT_BUILD_RESOURCE,
    DevelopmentBuild,
    HUB_INSTALLER_BASENAME,
    HUB_VERSION,
    HUB_WINDOWS_VERSION,
    read_bundled_development_build,
)


class HubVersionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[2]

    def test_hub_release_version_is_product_owned(self) -> None:
        self.assertEqual(HUB_VERSION, "0.3.0-alpha")
        self.assertEqual(HUB_WINDOWS_VERSION, "0.3.0.0")
        self.assertEqual(
            HUB_INSTALLER_BASENAME,
            "StreamhouseHub-0.3.0-alpha-Setup",
        )

        package_hub = (
            self.root / "tools" / "release" / "package_hub.ps1"
        ).read_text(encoding="utf-8")
        package_ai = (
            self.root / "tools" / "release" / "package_ai.ps1"
        ).read_text(encoding="utf-8")
        self.assertIn("products\\hub\\version.py", package_hub)
        self.assertIn("HUB_VERSION", package_hub)
        self.assertIn('"StreamhouseHub-$version-windows-x64.zip"', package_hub)
        self.assertIn("shared\\streamhouse_runtime\\version.py", package_ai)
        self.assertNotIn("products\\hub\\version.py", package_ai)

    def test_installer_metadata_matches_hub_version_and_identity(self) -> None:
        installer = (
            self.root / "tools" / "packaging" / "StreamhouseHub.iss"
        ).read_text(encoding="utf-8")
        self.assertIn(f'#define AppVersion "{HUB_VERSION}"', installer)
        self.assertIn(
            f'#define AppNumericVersion "{HUB_WINDOWS_VERSION}"',
            installer,
        )
        self.assertIn(
            f'#define AppInstallerBasename "{HUB_INSTALLER_BASENAME}"',
            installer,
        )
        self.assertIn("OutputBaseFilename={#AppInstallerBasename}", installer)
        self.assertIn(
            "VersionInfoOriginalFileName={#AppInstallerBasename}.exe",
            installer,
        )
        self.assertIn("VersionInfoProductVersion={#AppNumericVersion}", installer)
        self.assertIn("VersionInfoProductTextVersion={#AppVersion}", installer)
        self.assertIn("VersionInfoVersion={#AppNumericVersion}", installer)
        self.assertIn("AppId={{B16DA343-4773-4819-B505-65911DA0675B}", installer)

    def test_windows_executable_metadata_matches_hub_version(self) -> None:
        metadata = (
            self.root / "tools" / "packaging" / "windows-hub-version-info.txt"
        ).read_text(encoding="utf-8")
        numeric_tuple = tuple(int(part) for part in HUB_WINDOWS_VERSION.split("."))
        self.assertIn(f"filevers={numeric_tuple}", metadata)
        self.assertIn(f"prodvers={numeric_tuple}", metadata)
        self.assertIn(f"u'FileVersion', u'{HUB_VERSION}'", metadata)
        self.assertIn(f"u'ProductVersion', u'{HUB_VERSION}'", metadata)

    def test_active_hub_release_files_have_no_stale_alpha_version(self) -> None:
        active_files = (
            self.root / "products" / "hub" / "version.py",
            self.root / "tools" / "release" / "package_hub.ps1",
            self.root / "tools" / "packaging" / "StreamhouseHub.iss",
            self.root / "tools" / "packaging" / "windows-hub-version-info.txt",
        )
        stale_patterns = (
            re.compile(r"0\.1\.0-alpha"),
            re.compile(r"0\.1\.0\.0"),
            re.compile(r"StreamhouseHub-0\.1\.0-alpha"),
            re.compile(r"0\.2\.0-alpha"),
            re.compile(r"0\.2\.0\.0"),
            re.compile(r"StreamhouseHub-0\.2\.0-alpha"),
        )
        for path in active_files:
            contents = path.read_text(encoding="utf-8")
            for pattern in stale_patterns:
                self.assertIsNone(pattern.search(contents), f"{path}: {pattern.pattern}")

    def test_development_build_is_read_only_from_the_frozen_bundle(self) -> None:
        label = "Version 0.4.0-alpha — Twitch Stream Information (Pass 4)"
        commit = "a123456789" * 4
        metadata = {"label": label, "source_commit": commit}
        with TemporaryDirectory() as directory:
            resource = Path(directory) / DEVELOPMENT_BUILD_RESOURCE
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "_MEIPASS", directory, create=True
            ):
                self.assertIsNone(read_bundled_development_build())
                resource.write_text(json.dumps(metadata), encoding="utf-8-sig")
                self.assertEqual(read_bundled_development_build(), DevelopmentBuild(label, commit))
                for source_commit in (None, "abc", "x" * 40, commit + "\n", 42):
                    with self.subTest(source_commit=source_commit):
                        resource.write_text(
                            json.dumps({**metadata, "source_commit": source_commit}), encoding="utf-8"
                        )
                        self.assertEqual(read_bundled_development_build(), DevelopmentBuild(label))
                resource.write_text("invalid JSON", encoding="utf-8")
                self.assertIsNone(read_bundled_development_build())
                resource.write_text(json.dumps({**metadata, "label": label + "\n"}), encoding="utf-8")
                self.assertIsNone(read_bundled_development_build())
            resource.write_text(json.dumps(metadata), encoding="utf-8")
            with patch.object(sys, "frozen", False, create=True), patch.object(
                sys, "_MEIPASS", directory, create=True
            ):
                self.assertIsNone(read_bundled_development_build())

    def test_build_and_release_scripts_share_the_development_marker(self) -> None:
        for filename in (
            "tools/build/build_hub.ps1",
            "tools/release/package_hub.ps1",
            "tools/packaging/StreamhouseHub.iss",
        ):
            with self.subTest(filename=filename):
                script = (self.root / filename).read_text(encoding="utf-8")
                self.assertIn(DEVELOPMENT_BUILD_RESOURCE, script)
                if not filename.endswith("build_hub.ps1"):
                    self.assertIn("Cannot release a development bundle", script)


if __name__ == "__main__":
    unittest.main()
