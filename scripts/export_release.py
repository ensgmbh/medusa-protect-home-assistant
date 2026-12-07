#!/usr/bin/env python3
"""Build a local, history-free release payload from an explicit public allowlist."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import stat
import struct
import sys
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "medusa_protect"
RUNTIME = f"custom_components/{DOMAIN}/"
RUNTIME_FILES = (
    "__init__.py",
    "api.py",
    "binary_sensor.py",
    "button.py",
    "close_controller.py",
    "command_models.py",
    "command_store.py",
    "config_flow.py",
    "const.py",
    "consumption_store.py",
    "coordinator.py",
    "diagnostics.py",
    "entity.py",
    "manifest.json",
    "models.py",
    "quality_scale.yaml",
    "refresh_models.py",
    "sensor.py",
    "session_store.py",
    "valve.py",
    "translations/de.json",
    "translations/en.json",
    "brand/icon.png",
    "brand/icon@2x.png",
)
PUBLIC_FILES = (
    ".gitignore",
    "README.md",
    "README.de.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "NOTICE",
    "CHANGELOG.md",
    "SECURITY.md",
    "hacs.json",
    "pyproject.toml",
    "docs/TESTING.md",
    "docs/CUSTOMER_GUIDE.md",
    "docs/CUSTOMER_GUIDE.de.md",
    "docs/images/medusa-home-assistant.svg",
    "scripts/verify.py",
    "scripts/export_release.py",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    ".github/pull_request_template.md",
    ".github/workflows/hacs.yml",
    ".github/workflows/hassfest.yml",
    ".github/workflows/python-checks.yml",
    ".github/workflows/ha-compatibility.yml",
    "tests/__init__.py",
    "tests/ha_compatibility.py",
    "tests/refresh_transport.py",
    "tests/session_store_stub.py",
    "tests/test_api.py",
    "tests/test_config_flow.py",
    "tests/test_consumption_store.py",
    "tests/test_close_controller.py",
    "tests/test_close_button.py",
    "tests/test_command_models.py",
    "tests/test_command_store.py",
    "tests/test_coordinator.py",
    "tests/test_diagnostics.py",
    "tests/test_entity_platforms.py",
    "tests/test_ha_readonly_entities.py",
    "tests/test_init.py",
    "tests/test_models.py",
    "tests/test_refresh_lifecycle.py",
    "tests/test_refresh_store.py",
    "tests/test_release_export.py",
    "tests/test_valve_registry_migration.py",
)
# Reviewed optional public files; presence never widens the allowlist.
OPTIONAL_FILES = (
    RUNTIME + "services.yaml",
    "tests/test_command_store.py",
    "tests/test_valve_close.py",
    ".github/workflows/release.yml",
    "brand/icon.png",
    "brand/icon@2x.png",
)
ALLOWED_PNG_CHUNKS = {
    b"IHDR",
    b"IDAT",
    b"IEND",
    b"PLTE",
    b"tRNS",
    b"sRGB",
    b"gAMA",
    b"cHRM",
    b"pHYs",
}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
EMAIL = re.compile(r"[A-Z0-9._%+-]+@([A-Z0-9.-]+\.[A-Z]{2,})", re.I)
SENSITIVE = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@", re.I),
    re.compile(r"(?im)^\s*>?\s*(?:\*\*)?PRIVATE (?:RELEASE|SECURITY|SAFETY) RECORD"),
    re.compile(r"(?i)\bA[0-9][A-F0-9]{10}\b"),
    re.compile(r"(?i)(?:[A-Z]:[\\/]+Users[\\/]+|/Users/|/home/)[A-Za-z][^\s/\\]+"),
)
CREDENTIAL = re.compile(
    r"""(?ix)["']?(?:password|access_token|refresh_token|api_key|client_secret)["']?
    \s*[:=]\s*["']([^"'\r\n]+)["']"""
)
UUID = re.compile(r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b")
SYNTHETIC_UUIDS = {
    f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}"
    for digit in "1234567"
}
CREDENTIAL_KEYS = {
    "password",
    "access_token",
    "refresh_token",
    "api_key",
    "client_secret",
}
SYNTHETIC_CREDENTIAL = re.compile(
    r"^(?:(?:access|refresh|session|customer|device|token|secret|password|example|test|"
    r"old|new|invalid|expired|rotated|sensitive|private|never|do-not|not-a|"
    r"must-not|sentinel|redacted)(?:[-_][A-Za-z0-9_.-]+)?|\*+|\[redacted\])$",
    re.I,
)
SYNTHETIC_INVALID_CREDENTIALS = {
    " ",
    "token\r\ninjected-header",
    "unexpected whitespace",
}


class ExportError(RuntimeError):
    """An export boundary failed; messages never contain source contents."""


def _fail(label: str, names: list[str]) -> None:
    raise ExportError(f"{label}: {', '.join(sorted(set(names)))}")


def _is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _safe_path(source: Path, relative: str) -> Path:
    path = source / relative
    for part in (path, *path.parents):
        if _is_link(part):
            _fail("Linked path refused", [relative])
        if part == source:
            break
    if not path.is_file():
        _fail("Not a regular file", [relative])
    return path


def _clean_png(data: bytes) -> bytes | None:
    """Keep image bytes intact and omit EXIF/text metadata from the export."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    chunks = [data[:8]]
    offset = 8
    seen_header = False
    seen_data = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        metadata = kind in {b"eXIf", b"tEXt", b"zTXt", b"iTXt"}
        if (
            kind not in ALLOWED_PNG_CHUNKS and not metadata
        ) or offset + length + 12 > len(data):
            return None
        if not seen_header and kind != b"IHDR":
            return None
        crc = struct.unpack(">I", data[offset + length + 8 : offset + length + 12])[0]
        if zlib.crc32(data[offset + 4 : offset + length + 8]) != crc:
            return None
        seen_header = True
        seen_data |= kind == b"IDAT"
        if not metadata:
            chunks.append(data[offset : offset + length + 12])
        offset += length + 12
        if kind == b"IEND":
            return (
                b"".join(chunks)
                if length == 0 and seen_data and offset == len(data)
                else None
            )
    return None


def _credential_values(name: str, text: str) -> list[str]:
    if name.startswith(RUNTIME + "translations/"):
        return []  # Credential keys here name UI labels; other secret scans still apply.
    if not name.endswith(".py"):
        return [match.group(1) for match in CREDENTIAL.finditer(text)]
    try:
        tree = ast.parse(text)
    except SyntaxError:
        _fail("Python review required", [name])
    found = []
    for node in ast.walk(tree):
        pairs = []
        if isinstance(node, ast.Dict):
            pairs = zip(node.keys, node.values, strict=True)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            pairs = [
                (ast.Constant(target.id), node.value)
                for target in targets
                if isinstance(target, ast.Name)
            ]
        elif isinstance(node, ast.keyword):
            pairs = [(ast.Constant(node.arg), node.value)]
        for key, value in pairs:
            if (
                isinstance(key, ast.Constant)
                and key.value in CREDENTIAL_KEYS
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                found.append(value.value)
    return found


def _safe_content(name: str, data: bytes) -> bytes:
    if name.endswith(".png"):
        clean = _clean_png(data)
        if clean is None:
            _fail("Image review required", [name])
        return clean
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeError:
        _fail("Non-text public file", [name])
    if "\x00" in text or any(pattern.search(text) for pattern in SENSITIVE):
        _fail("Content review required", [name])
    for match in UUID.finditer(text):
        if not name.startswith("tests/") or match.group(0) not in SYNTHETIC_UUIDS:
            _fail("Content review required", [name])
    for match in EMAIL.finditer(text):
        if match.group(0) == "icon@2x.png":
            continue
        domain = match.group(1).lower()
        if domain not in {"example.com", "example.org", "example.net"} and not (
            domain.endswith((".test", ".invalid"))
        ):
            _fail("Content review required", [name])
    for value in _credential_values(name, text):
        # Only obvious synthetic credentials are valid in public test fixtures.
        if not name.startswith("tests/") or not (
            SYNTHETIC_CREDENTIAL.fullmatch(value)
            or value in SYNTHETIC_INVALID_CREDENTIALS
        ):
            _fail("Content review required", [name])
    return text.encode("utf-8")


def collect_files(source: Path) -> dict[str, bytes]:
    """Read and validate the exact public payload before creating any output."""
    if not source.is_dir() or _is_link(source):
        raise ExportError("Invalid source directory")
    names = [*PUBLIC_FILES, *(RUNTIME + name for name in RUNTIME_FILES)]
    names.extend(name for name in OPTIONAL_FILES if (source / name).exists())
    missing = [name for name in names if not (source / name).exists()]
    if missing:
        _fail("Missing public files", missing)
    expected = set(names)
    # A newly added runtime module/test must be reviewed, never silently omitted.
    for directory in (source / RUNTIME, source / "tests"):
        for path in directory.rglob("*"):
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(source).as_posix()
            if _is_link(path):
                _fail("Linked path refused", [relative])
            if path.is_file() and relative not in expected:
                _fail("Unreviewed runtime/test file", [relative])
    payload = {}
    total = 0
    for name in sorted(expected):
        path = _safe_path(source, name)
        if path.stat().st_size > MAX_FILE_BYTES:
            _fail("Public file too large", [name])
        data = path.read_bytes()
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            _fail("Public payload too large", [name])
        payload[name] = _safe_content(name, data)
    return payload


def export_release(source: Path, destination: Path) -> dict:
    """Create repository/, runtime ZIP and deterministic checksum inventory."""
    source = source.absolute()
    destination = destination.absolute()
    for parent in (source, *source.parents):
        if _is_link(parent):
            raise ExportError("Source directory must not be linked")
    if destination.exists() or destination.is_symlink():
        raise ExportError("Destination must not exist")
    if not destination.parent.is_dir():
        raise ExportError("Destination parent must already exist")
    for parent in (destination.parent, *destination.parent.parents):
        if _is_link(parent):
            raise ExportError("Destination parent must not be linked")
    resolved_destination = destination.resolve()
    if resolved_destination.is_relative_to(source.resolve()):
        raise ExportError("Destination must be outside the source directory")
    payload = collect_files(source)
    try:
        version = json.loads(payload[RUNTIME + "manifest.json"])["version"]
        if not isinstance(version, str) or not re.fullmatch(
            r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise ExportError("Invalid release version: manifest.json") from None

    destination.mkdir()  # Exclusive creation; an existing target is never overwritten.
    try:
        repository = destination / "repository"
        repository.mkdir()
        for name, data in payload.items():
            target = repository / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(data)
        archive_name = f"{DOMAIN}-{version}.zip"
        archive_path = destination / archive_name
        with zipfile.ZipFile(
            archive_path, "x", compression=zipfile.ZIP_STORED
        ) as archive:
            for name, data in payload.items():
                if not name.startswith(RUNTIME) and name not in {"LICENSE", "NOTICE"}:
                    continue
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                info.compress_type = zipfile.ZIP_STORED
                archive.writestr(info, data)
        inventory = {
            "schema": 1,
            "version": version,
            "publicationStatus": "local_review_only",
            "repositoryFiles": [
                {
                    "path": name,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
                for name, data in payload.items()
            ],
            "runtimeArchive": {
                "path": archive_name,
                "sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                "bytes": archive_path.stat().st_size,
            },
        }
        with (destination / "EXPORT_MANIFEST.json").open(
            "x", encoding="utf-8"
        ) as handle:
            handle.write(json.dumps(inventory, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError, zipfile.BadZipFile):
        raise ExportError(
            "Incomplete destination; review locally and do not publish"
        ) from None
    return inventory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "destination", type=Path, help="new directory outside this checkout"
    )
    args = parser.parse_args()
    try:
        inventory = export_release(ROOT, args.destination)
    except (ExportError, OSError) as error:
        # OSError strings may contain private absolute paths; never print them.
        message = (
            str(error) if isinstance(error, ExportError) else "Filesystem access failed"
        )
        print(f"Export refused: {message}", file=sys.stderr)
        return 1
    print(
        f"Local review export ready: {len(inventory['repositoryFiles'])} files; "
        f"{inventory['runtimeArchive']['path']}. No publication performed."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
