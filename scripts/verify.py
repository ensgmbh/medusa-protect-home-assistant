#!/usr/bin/env python3
"""Fast repository checks that require no third-party packages."""

from __future__ import annotations

import ast
import json
import py_compile
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "medusa_protect"
TRANSLATIONS = INTEGRATION / "translations"

REQUIRED_FILES = (
    ROOT / "README.md",
    ROOT / "README.de.md",
    ROOT / "LICENSE",
    ROOT / "NOTICE",
    ROOT / "CHANGELOG.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
    ROOT / "docs" / "TESTING.md",
    ROOT / "docs" / "CUSTOMER_GUIDE.md",
    ROOT / "docs" / "CUSTOMER_GUIDE.de.md",
    ROOT / "docs" / "images" / "medusa-home-assistant.svg",
    ROOT / "hacs.json",
    ROOT / "pyproject.toml",
    INTEGRATION / "diagnostics.py",
    INTEGRATION / "manifest.json",
    INTEGRATION / "quality_scale.yaml",
    INTEGRATION / "brand" / "icon.png",
    INTEGRATION / "brand" / "icon@2x.png",
    TRANSLATIONS / "de.json",
    TRANSLATIONS / "en.json",
    ROOT / ".github" / "workflows" / "hacs.yml",
    ROOT / ".github" / "workflows" / "hassfest.yml",
    ROOT / ".github" / "workflows" / "python-checks.yml",
    ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml",
    ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml",
    ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.yml",
    ROOT / ".github" / "pull_request_template.md",
)

EXPECTED_ENTITY_KEYS = {
    "binary_sensor": {"connectivity", "leak"},
    "button": {"close_water", "open_water"},
    "sensor": {
        "last_seen",
        "today_water_consumption",
        "total_water_consumption",
        "last_hour_average_flow",
        "water_temperature",
        "water_pressure",
        "last_pressure_test",
        "last_pressure_test_at",
        "data_freshness",
        "close_command_state",
        "open_command_state",
        "valve_state",
    },
    "valve": {"water_valve"},
}

SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)\."
    r"(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
HOME_ASSISTANT_VERSION_PATTERN = re.compile(r"^20\d{2}\.\d{1,2}\.\d+$")


class VerificationError(RuntimeError):
    """Raised when a repository invariant is not satisfied."""


def load_json(path: Path) -> dict[str, Any]:
    """Load a JSON object with a useful failure message."""

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise VerificationError(
            f"Invalid JSON in {path.relative_to(ROOT)}: {err}"
        ) from err
    if not isinstance(value, dict):
        raise VerificationError(f"Expected a JSON object in {path.relative_to(ROOT)}")
    return value


def leaf_paths(value: Any, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """Return every leaf path in a nested JSON structure."""

    if isinstance(value, dict):
        paths: set[tuple[str, ...]] = set()
        for key, nested in value.items():
            paths.update(leaf_paths(nested, (*prefix, key)))
        return paths
    return {prefix}


def check_required_files() -> None:
    """Ensure every release-support file exists in its canonical location."""

    missing = [
        str(path.relative_to(ROOT)) for path in REQUIRED_FILES if not path.is_file()
    ]
    if missing:
        raise VerificationError(f"Missing required files: {', '.join(missing)}")
    if (INTEGRATION / "strings.json").exists():
        raise VerificationError(
            "Custom integrations must ship complete translations/en.json instead of strings.json"
        )


def check_manifest() -> None:
    """Validate integration and HACS release metadata."""

    manifest = load_json(INTEGRATION / "manifest.json")
    expected = {
        "domain": "medusa_protect",
        "config_flow": True,
        "integration_type": "hub",
        "iot_class": "cloud_polling",
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise VerificationError(f"manifest.json must contain {key}={value!r}")
    version = manifest.get("version")
    if not isinstance(version, str) or SEMVER_PATTERN.fullmatch(version) is None:
        raise VerificationError("manifest.json must contain a valid SemVer version")
    if "alpha" in version.lower():
        raise VerificationError(
            "Customer release metadata must not use an alpha version"
        )
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    if version not in changelog:
        raise VerificationError(
            "The manifest version must have a matching CHANGELOG.md section"
        )

    hacs = load_json(ROOT / "hacs.json")
    if hacs.get("name") != "Medusa Protect" or hacs.get("render_readme") is not True:
        raise VerificationError("hacs.json must expose the Medusa Protect README")
    minimum_home_assistant = hacs.get("homeassistant")
    if (
        not isinstance(minimum_home_assistant, str)
        or HOME_ASSISTANT_VERSION_PATTERN.fullmatch(minimum_home_assistant) is None
    ):
        raise VerificationError(
            "hacs.json must declare a stable minimum Home Assistant version"
        )


def check_license() -> None:
    """Require the approved license, attribution, and trademark boundary."""

    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    if "Apache License" not in license_text or "Version 2.0" not in license_text:
        raise VerificationError("LICENSE must contain Apache License 2.0")

    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    for required in (
        "Copyright 2026 Medusa Installationsservices GmbH",
        "Medusa Protect",
        "grants no permission",
    ):
        if required not in notice:
            raise VerificationError(f"NOTICE attribution missing: {required!r}")


def check_translations() -> None:
    """Require complete German and English translations with identical keys."""

    english = load_json(TRANSLATIONS / "en.json")
    german = load_json(TRANSLATIONS / "de.json")
    english_paths = leaf_paths(english)
    german_paths = leaf_paths(german)
    if english_paths != german_paths:
        missing_de = sorted(".".join(path) for path in english_paths - german_paths)
        missing_en = sorted(".".join(path) for path in german_paths - english_paths)
        raise VerificationError(
            f"Translation keys differ; missing in de={missing_de}, missing in en={missing_en}"
        )

    for language, payload in (("en", english), ("de", german)):
        options = payload.get("options", {})
        option_data = options.get("step", {}).get("init", {}).get("data", {})
        if (
            "allowed_close_device_ids" not in option_data
            or "allowed_open_device_ids" not in option_data
            or "allow_valve_close" in option_data
            or "invalid_close_devices" not in options.get("error", {})
            or "invalid_open_devices" not in options.get("error", {})
        ):
            raise VerificationError("Options must describe explicit per-device shutoff")
        abort_messages = payload.get("config", {}).get("abort", {})
        if (
            not isinstance(abort_messages, dict)
            or "wrong_account" not in abort_messages
        ):
            raise VerificationError(
                f"translations/{language}.json must translate the wrong_account abort reason"
            )
        entities = payload.get("entity")
        if not isinstance(entities, dict):
            raise VerificationError(
                f"translations/{language}.json has no entity section"
            )
        for platform, expected_keys in EXPECTED_ENTITY_KEYS.items():
            actual = entities.get(platform)
            if not isinstance(actual, dict) or set(actual) != expected_keys:
                raise VerificationError(
                    f"translations/{language}.json {platform} keys must be "
                    f"{sorted(expected_keys)}"
                )

    serialized = json.dumps({"en": english, "de": german}, ensure_ascii=False)
    if "{%" in serialized or "[%key:" in serialized:
        raise VerificationError(
            "Translation indirection/placeholders are not supported here"
        )


def check_python() -> None:
    """Compile every module without importing Home Assistant dependencies."""

    python_files = sorted(INTEGRATION.glob("*.py"))
    if not python_files:
        raise VerificationError("No Python integration modules found")
    with tempfile.TemporaryDirectory(prefix="medusa-ha-verify-") as temporary:
        destination = Path(temporary)
        for source in python_files:
            try:
                py_compile.compile(
                    str(source),
                    cfile=str(destination / f"{source.stem}.pyc"),
                    doraise=True,
                )
                ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            except (OSError, SyntaxError, py_compile.PyCompileError) as err:
                raise VerificationError(
                    f"Python validation failed for {source.name}: {err}"
                ) from err


def check_api_boundaries() -> None:
    """Protect customer APIs and explicit, independently guarded valve actions."""

    runtime_files = sorted(INTEGRATION.glob("*.py"))
    runtime = "\n".join(path.read_text(encoding="utf-8") for path in runtime_files)
    constants = (INTEGRATION / "const.py").read_text(encoding="utf-8")
    if 'API_BASE_URL = "https://api.medusa-protect.com/v1"' not in constants:
        raise VerificationError(
            "The integration must use the approved customer API base URL"
        )
    for required in (
        "/auth/home-assistant/login",
        "/auth/home-assistant/refresh",
        "/auth/home-assistant/revoke",
        "/home-assistant/profile",
        "/home-assistant/devices",
    ):
        if required not in runtime:
            raise VerificationError(f"Missing customer-scoped endpoint: {required}")

    if 'API_CLIENT_HEADER = "home-assistant"' not in constants:
        raise VerificationError("Dedicated Home Assistant client header required")
    api_source = (INTEGRATION / "api.py").read_text(encoding="utf-8")
    if "allow_redirects=False" not in api_source:
        raise VerificationError("Authenticated API requests must disable redirects")

    for forbidden in (
        "open-valve",
        "close-valve",
        "/customers/me",
        "operations.medusa",
        "ValveEntityFeature.OPEN",
        "async_set_valve",
        "MedusaValveOpen",
    ):
        if forbidden in runtime:
            raise VerificationError(
                f"Forbidden device operation or API boundary: {forbidden}"
            )

    tree = ast.parse(api_source)
    close_function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_async_valve_action"
    )
    close_requests = [
        node
        for node in ast.walk(close_function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_request"
    ]
    if len(close_requests) != 1:
        raise VerificationError(
            "Each valve action must contain exactly one HTTP request"
        )
    close_request = close_requests[0]
    options = {item.arg: item.value for item in close_request.keywords}
    for key, expected in (("retry_on_unauthorized", False), ("expected_status", 202)):
        node = options.get(key)
        if not isinstance(node, ast.Constant) or node.value != expected:
            raise VerificationError(f"Close must set {key}={expected}")
    if "extra_headers" not in options or "Idempotency-Key" not in api_source:
        raise VerificationError("Close requires a validated idempotency key")
    body = options.get("json_body")
    if not isinstance(body, ast.Dict) or body.keys:
        raise VerificationError("Valve commands require an empty body")
    for action in ("close", "open"):
        function = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == f"async_{action}_valve"
        )
        calls = [
            node
            for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_async_valve_action"
        ]
        if len(calls) != 1 or not any(
            keyword.arg == "action"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == action
            for keyword in calls[0].keywords
        ):
            raise VerificationError("Each button must bind its own fixed direction")
    for guard in ("can_open_valve", "customer:valve:open", "required_scope"):
        if guard not in api_source:
            raise VerificationError(f"Missing API opening guard: {guard}")
    for filename, required in (
        ("coordinator.py", "CONF_ALLOWED_CLOSE_DEVICE_IDS"),
        ("coordinator.py", "CONF_ALLOWED_OPEN_DEVICE_IDS"),
        ("valve.py", "close_enabled"),
        ("button.py", "valve_action_available"),
        ("button.py", "MedusaOpenButton"),
        ("close_controller.py", "async_reconcile"),
        ("command_store.py", "atomic_writes=True"),
    ):
        if required not in (INTEGRATION / filename).read_text(encoding="utf-8"):
            raise VerificationError(f"Missing close guard in {filename}")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "_request" or not node.args:
            continue
        method = node.args[0]
        if not isinstance(method, ast.Constant):
            continue  # Internal GET retry retains the original method.
        if method.value == "GET":
            continue
        if node is close_request:
            if method.value != "POST" or "/valve/{action}" not in ast.unparse(
                node.args[1]
            ):
                raise VerificationError(
                    "Valve actions must use the dedicated direction POST"
                )
            continue
        if (
            method.value != "POST"
            or len(node.args) < 2
            or not isinstance(node.args[1], ast.Constant)
        ):
            raise VerificationError("Unexpected API write method")
        if node.args[1].value not in {
            "/auth/home-assistant/login",
            "/auth/home-assistant/refresh",
            "/auth/home-assistant/refresh/recoverable",
            "/auth/home-assistant/revoke",
        }:
            raise VerificationError(
                "Only session lifecycle and explicit valve POSTs are allowed"
            )


def check_readme() -> None:
    """Keep installation, cloud dependency and control limitations explicit."""

    requirements = {
        "README.md": (
            "hacs catalog",
            "marketplace",
            "internet access",
            "does not automatically resend",
            "does not replace",
        ),
        "README.de.md": (
            "hacs-katalog",
            "marketplace",
            "internetverbindung",
            "nicht automatisch erneut",
            "ersetzt weder",
        ),
    }
    for filename, required_statements in requirements.items():
        readme = (ROOT / filename).read_text(encoding="utf-8").lower()
        for required in required_statements:
            if required not in readme:
                raise VerificationError(
                    f"{filename} safety statement missing: {required!r}"
                )


def check_diagnostics() -> None:
    """Keep downloadable diagnostics free of direct customer and device identity."""

    source = (INTEGRATION / "diagnostics.py").read_text(encoding="utf-8")
    for forbidden in (
        "device.name",
        "device.serial_number",
        '"device_id":',
        '"email":',
        '"total_volume_liters":',
        '"today_consumption":',
    ):
        if forbidden in source:
            raise VerificationError(
                f"Diagnostics must not expose identity or usage data: {forbidden}"
            )


def main() -> int:
    """Run all checks and return a process-compatible status."""

    checks = (
        check_required_files,
        check_manifest,
        check_license,
        check_translations,
        check_python,
        check_api_boundaries,
        check_readme,
        check_diagnostics,
    )
    try:
        for check in checks:
            check()
    except VerificationError as err:
        print(f"verification failed: {err}", file=sys.stderr)
        return 1
    print("Medusa Protect Home Assistant repository verification passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
