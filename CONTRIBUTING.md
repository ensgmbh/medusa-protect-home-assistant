# Contributing to Medusa Protect

Thank you for helping improve Medusa Protect for Home Assistant. The integration
connects a real water installation to a customer's smart home. Changes should
keep its behavior predictable, its status truthful and its data private.

## Start with the right channel

- Use [GitHub Issues](https://github.com/ensgmbh/medusa-protect-home-assistant/issues)
  for reproducible integration defects and focused feature requests.
- Contact [Medusa Support](https://support.medusa-protect.com) for account,
  device, installation, leak or physical valve questions.
- Follow [Security](SECURITY.md) for private vulnerability reports.

Include the integration and Home Assistant versions, installation method,
expected and observed behavior, and minimal reproduction steps. Use synthetic
data; do not attach customer details or raw server responses.

## Development and checks

Use the Python version declared in the repository's workflow. Run:

```sh
python scripts/verify.py
python -m unittest discover -s tests -v
python -m ruff check .
python -m ruff format --check .
```

Keep changes focused. Explain the user-visible problem, resulting behavior,
validation, and any implications for authentication, data retention or valve
control. Add tests for changed behavior and important failure paths. See
[Testing](docs/TESTING.md) for release and runtime verification.

Keep English and German documentation and translations aligned. Use Medusa
terminology throughout the customer experience. Describe cloud polling,
measurement age and catalog installation accurately: Marketplace on Home
Assistant 2026.11 or newer, HACS on supported earlier versions. Medusa Protect is
listed in that catalog but remains a separately installed integration.
Do not imply local control, instantaneous measurements, guaranteed delivery,
Home Assistant Core inclusion or Home Assistant endorsement.

## Behavioral requirements

- Use only the dedicated customer-scoped Medusa API. Keep Production and
  Development identities and sessions separate.
- Discover devices belonging to the signed-in customer. Never replace a missing
  intended device with the first device returned by the API.
- Leave missing or ambiguous values unknown. Keep connectivity separate from
  data freshness; use documented units and measurement timestamps.
- Keep current leak status independent of historical pressure-test outcomes.
- Closing and opening are separate explicit actions, each requiring its own
  device opt-in. Opening additionally requires account permission and a current
  no-leak state. Lifecycle events never send valve commands.
- Preserve the read-only valve-position sensor and separate action buttons.
  Do not reintroduce a toggle or an unguarded generic valve action. Preserve
  disabled legacy entities and their history when upgrading existing entries.
- Reserve each command durably before submission. Never replay it after timeout,
  restart, token refresh or reconnect. Read the outcome to reconcile uncertainty.
- An unresolved command in either direction blocks both actions. Never remove
  or reclassify the journal merely to permit another action.
- Preserve consumption request budgets and server cooldowns across restarts.
  A consumption-only failure must not disable unrelated device monitoring.
- Keep credentials, account/device identifiers, locations and real usage history
  out of logs, public fixtures, screenshots and downloadable diagnostics.

Command changes need tests for separate permissions, stale/offline states,
concurrent calls, uncertain submission, persistence failure, restart recovery
and server rejection. Offline tests do not prove physical valve movement.

## Release packaging

The exporter creates a deterministic, history-free package from an explicit
allowlist of public source, documentation and tests:

```sh
python scripts/export_release.py ../medusa-ha-release-review
```

The target must not exist. New files require an explicit allowlist entry.
Inspect `EXPORT_MANIFEST.json`, file and ZIP checksums, and the complete exported
content. Run the normal checks again in its `repository` directory. Automated
scans do not replace a review of text, images and repository history.

HACS and Hassfest validation must pass without ignored checks. Review the
release notes, supported Home Assistant versions and compatibility of persisted
sessions and command journals before publication. A successful export or CI
run does not by itself authorize a release or prove a physical field test.
