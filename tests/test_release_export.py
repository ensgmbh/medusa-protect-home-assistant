"""Exercise release-export isolation, privacy checks and reproducibility."""

from __future__ import annotations

import importlib.util
import json
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "export_release.py"
SPEC = importlib.util.spec_from_file_location("release_export", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def png_chunk(kind: bytes, payload: bytes = b"") -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def fixture_png() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        + png_chunk(b"IEND")
    )


class ReleaseExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="medusa-export-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()
        for name in (
            *release.PUBLIC_FILES,
            *(release.RUNTIME + item for item in release.RUNTIME_FILES),
        ):
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = b"# public\r\n" if name.endswith(".py") else b"public\r\n"
            path.write_bytes(fixture_png() if name.endswith(".png") else data)
        self.write(
            release.RUNTIME + "manifest.json",
            json.dumps({"version": "0.1.0-beta.3"}),
        )

    def write(self, name: str, content: str) -> None:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_export_omits_private_material_and_zip_has_runtime_and_license(
        self,
    ) -> None:
        for name in (
            ".git/config",
            "AGENTS.md",
            ".env",
            "docs/PRIVATE_REPORT.md",
            "customer-export.csv",
        ):
            self.write(name, "PRIVATE MATERIAL")
        target = self.base / "export"
        inventory = release.export_release(self.source, target)
        names = {item["path"] for item in inventory["repositoryFiles"]}
        self.assertNotIn("AGENTS.md", names)
        self.assertEqual(
            {name for name in names if name.startswith("docs/")},
            {
                "docs/TESTING.md",
                "docs/CUSTOMER_GUIDE.md",
                "docs/CUSTOMER_GUIDE.de.md",
                "docs/images/medusa-home-assistant.svg",
            },
        )
        self.assertFalse((target / "repository/.git").exists())
        self.assertEqual((target / "repository/README.md").read_bytes(), b"public\n")
        with zipfile.ZipFile(target / inventory["runtimeArchive"]["path"]) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {
                    name
                    for name in names
                    if name.startswith(release.RUNTIME) or name in {"LICENSE", "NOTICE"}
                },
            )
        self.assertEqual(inventory["publicationStatus"], "local_review_only")

    def test_repeat_exports_are_byte_identical(self) -> None:
        first, second = self.base / "one", self.base / "two"
        release.export_release(self.source, first)
        release.export_release(self.source, second)
        files = [path.relative_to(first) for path in first.rglob("*") if path.is_file()]
        for relative in files:
            self.assertEqual(
                (first / relative).read_bytes(), (second / relative).read_bytes()
            )

    def test_existing_destination_is_untouched(self) -> None:
        target = self.base / "existing"
        target.mkdir()
        marker = target / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(release.ExportError, "must not exist"):
            release.export_release(self.source, target)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_target_inside_source_is_rejected(self) -> None:
        with self.assertRaisesRegex(release.ExportError, "outside"):
            release.export_release(self.source, self.source / "output")

    def test_unreviewed_runtime_or_test_cannot_be_silently_omitted(self) -> None:
        for relative in (release.RUNTIME + "extra.py", "tests/test_private.py"):
            with self.subTest(relative=relative):
                path = self.source / relative
                path.write_text("private", encoding="utf-8")
                with self.assertRaisesRegex(release.ExportError, "Unreviewed"):
                    release.export_release(self.source, self.base / "export")
                self.assertFalse((self.base / "export").exists())
                path.unlink()

    def test_secret_or_identity_blocks_export_without_echoing_value(self) -> None:
        values = (
            "ghp_" + "Z" * 36,
            "person@" + "private-business.testdomain",
            "A000" + "12345678",
            "password = " + repr("undisclosed-production-credential"),
            "-----BEGIN " + "PRIVATE KEY-----",
            "12345678-" + "1234-1234-1234-123456789abc",
        )
        for value in values:
            with self.subTest(kind=value[:3]):
                self.write("README.md", value)
                with self.assertRaises(release.ExportError) as caught:
                    release.export_release(self.source, self.base / "export")
                self.assertIn("README.md", str(caught.exception))
                self.assertNotIn(value, str(caught.exception))
                self.assertFalse((self.base / "export").exists())

    def test_synthetic_fixture_credentials_and_addresses_are_allowed(self) -> None:
        self.write(
            "tests/test_api.py", 'password = "secret-value"\n# user@example.test'
        )
        release.export_release(self.source, self.base / "export")

    def test_embedded_image_metadata_is_removed_without_changing_pixels(self) -> None:
        name = release.RUNTIME + "brand/icon.png"
        image = fixture_png()
        (self.source / name).write_bytes(
            image[:-12] + png_chunk(b"tEXt", b"private metadata") + image[-12:]
        )
        target = self.base / "export"
        release.export_release(self.source, target)
        self.assertEqual((target / "repository" / name).read_bytes(), image)

    def test_linked_public_file_is_rejected(self) -> None:
        path = self.source / "README.md"
        outside = self.base / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        path.unlink()
        try:
            path.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks is unavailable on this platform")
        with self.assertRaisesRegex(release.ExportError, "Linked"):
            release.export_release(self.source, self.base / "export")

    def test_manifest_version_cannot_escape_archive_destination(self) -> None:
        self.write(release.RUNTIME + "manifest.json", '{"version":"../../outside"}')
        with self.assertRaisesRegex(release.ExportError, "Invalid release version"):
            release.export_release(self.source, self.base / "export")
        self.assertFalse((self.base / "export").exists())


if __name__ == "__main__":
    unittest.main()
