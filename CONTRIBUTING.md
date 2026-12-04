# Contributing

Medusa Protect is a customer-facing cloud integration for a physical water
system. Keep behaviour predictable, reported states truthful and customer
data private. The beta.11 candidate remains private pending production API
acceptance and real-device approval.

## Scope and invariants

- Use only the dedicated customer-scoped API. Keep Development and Production
  identities and sessions separate.
- Discover the signed-in customer's devices. Never substitute the first device
  for missing intended hardware.
- Missing or ambiguous values stay unknown. Separate connectivity from freshness
  and use only documented units.
- Closing and opening are separate explicit actions, each disabled by default
  and requiring its own device opt-in. Opening additionally requires the
  dedicated session scope and a current confirmed no-leak state. Lifecycle
  events never send a valve command; closing must never act as a toggle.
- Valve position is a read-only enum sensor. Each direction uses its own button
  through `button.press`, with all coordinator and durable-journal guards.
  Never reintroduce an active valve entity or generic valve action. Preserve
  disabled legacy registry entries and their history on upgrade.
- Persist the command reservation before submission. Never replay a command
  after timeout, restart, token refresh or reconnect. Reconcile uncertainty by
  reading; a requested position is not a confirmed position.
- Logs, public fixtures, diagnostics and screenshots must not expose real
  credentials, identities, locations or consumption history.

Use [Medusa Support](https://support.medusa-protect.com) for accounts, devices,
leaks and uncertain physical states; [Security](SECURITY.md) for confidential
vulnerability reports. The private pilot has no public issue workflow yet.

## Checks and review

Use the Python version declared by the workflow:

```sh
python scripts/verify.py
python -m unittest discover -s tests -v
python -m ruff check .
python -m ruff format --check .
```

Add meaningful tests for changed behaviour and failure paths. Valve-control
changes cover separate opt-ins and scopes, stale/offline data, concurrent
requests, restart recovery, uncertain submission, persistence failure and
rejection of either action when its safeguards are not satisfied. An unresolved
command in either direction must block both actions without deleting its journal.
See [Testing](docs/TESTING.md). Dependency stubs do not replace HA runtime or
physical-device tests.

Keep English/German documentation and translations aligned. Describe cloud
polling without claiming local control, guaranteed delivery, HACS default
listing or Core approval. Explain the user-visible problem, resulting behaviour,
checks and session/privacy/valve implications in each focused change.

## Public source export

The development repository contains private release evidence. Never push its
history or copy its whole directory to a public repository. Create a fresh,
reviewable local export:

```sh
python scripts/export_release.py ../medusa-ha-release-review
```

The target must not exist. The exporter copies only named public files, rejects
links and detectable secrets/personal data, and creates a deterministic runtime
ZIP with SHA-256 inventory. New runtime/test files need an explicit allowlist
entry. Inspect the inventory and every public document: automated checks cannot
prove that arbitrary prose or images are safe. Exporting does not grant approval
or publish anything. Release decisions remain separate from code review.
