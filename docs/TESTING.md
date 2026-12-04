# Testing Medusa Protect for Home Assistant

Local verification of private candidate **0.1.0-beta.11** does not replace
production API and real-device acceptance. Simulated tests cannot prove device
reachability or physical valve movement.

## Local checks

Use the Python version declared by the workflow:

```sh
python scripts/verify.py
python -m unittest discover -s tests -v
python -m ruff check .
python -m ruff format --check .
```

The suite covers environment separation, configuration, reauthentication, token
rotation, device discovery, parsing, unknown states, polling, diagnostics,
command safety and release export boundaries. Record the actual revision and
results; do not reuse an older candidate's result.

Test the exporter separately when its boundaries change:

```sh
python -m unittest discover -s tests -p test_release_export.py -v
python scripts/export_release.py ../medusa-ha-release-review
```

Run the normal checks again in the exported `repository` directory. Inspect
`EXPORT_MANIFEST.json` and verify its file and ZIP checksums. Only named public
files are included; `docs/TESTING.md` is the only public document in `docs`.

## Real Home Assistant and API acceptance

Test the exact package on the declared minimum **2026.5.0** and the current stable
Home Assistant; record the actual versions. Verify:

1. Installation, restart, account/environment choice, complete device list and
   intended serial-number match, including empty or mismatched assignments.
2. Separate Development/Production entries, refresh, reauthentication, restart,
   failed session storage and removal.
3. The sixteen entity types in both environments (twelve sensors, two binary
   sensors and separate close/open buttons).
   Check actual units, consumption timezone/day boundaries, stale/missing values and
   privacy-safe diagnostics. Last device update starts disabled; each action
   is unavailable until its own device opt-in and current confirmed state.
   The two additional consumption sensors need the agreed backend contract:
   compare the actual lifetime meter and its observation time; verify full-hour
   coverage, reported litres / 60, interval metadata, zero vs. missing data,
   later corrections and hour/DST rollover. No peak or real-time flow is inferred.
   Confirm that the combined daily/hourly route stays within four calls per
   hour per device, including errors and midnight. These prepared optional
   sensors are not evidence that a deployed API already supplies those fields.
4. Offline devices, cloud failure, 401/403/429/5xx, cooldowns and recovery without
   fabricated safe states or automatic commands.
5. Upgrade, rollback, entity identities, local removal and the limits of
   server-side revocation while offline. Existing valve registry entries remain
   disabled for history; no active valve platform supplies generic controls.

Use an authorized test account and safe installation. Development evidence does
not prove Production behaviour. Retain account-isolation, ownership, revocation
and rate-limit evidence privately.

For recovery after reauthentication, verify GET-only lookup by the stored command
ID or exact original key, with the same customer and API environment checked
before/after the lookup and across token refresh. A changed customer/environment,
404, unknown/timed-out outcome or invalid timestamp must keep actions blocked.
Preserve the original journal session/action/key; do not select records from an
unresolved list or by matching time/position. The nine-field schema stays strict.

## Separate action field tests

Shutoff starts disabled. UI, services, automations and lifecycle events must not
bypass that default. Only an authorized operator may select the intended serial
number under **Allow water shutoff for these devices** for a supervised window
with safe site conditions. Verify that empty/legacy permissions, other devices,
newly discovered devices, unreadable devices and revoked permission cannot
initiate shutoff.
Use only the **Shut off water** button or `button.press` directed at that button.
Verify that the same guards reject direct calls without opt-in or current state.

Inspect the real Home Assistant device page and entity dialog with both known
and unknown valve state. Only the enum sensor displays position; there must be
no generic open/close valve controls. Validate this in the real frontend: feature
flags and dependency-stub tests alone do not establish the rendered controls.

Opening is a separate deliberate action. In this private candidate, confirm the intended device,
safe site conditions and operator authorization before enabling its independent
opening allowlist entry. Require the documented `customer:valve:open` scope on
the selected environment's session, a fresh online state, a known valve position and an
explicit no-leak state. Test missing scope, changed environment, stale,
offline, unknown/leaking state and a different/revoked device selection with
mock responses; these must block a direct opening call as well as the button.
No integration path may acknowledge a leak automatically or substitute another
device. Saving permission or restarting must send no command.

Check that local request progress appears immediately, without changing the
physical valve sensor optimistically. Follow queued/delivered through confirmed
or unconfirmed outcomes. Verify a late confirmation near the read deadline,
HTTP 429/cooldown, integration unload and session/device mismatch. Read-only
follow-up must end, must not block unrelated devices indefinitely and must
never submit a replacement command. Keep historical command confirmation
distinct from the latest device position, particularly after a later reopening
outside this integration. Pressing the close button twice must never open.
Verify separate opening and shutoff sensor identities, their action/progress/
journal attributes and safe diagnostic categories. A prior close confirmation
must never appear as a new opening confirmation or overwrite the current
physical state. An unresolved command in either direction and a running request
must block both buttons, including direct service calls. Upgrade an existing
unknown close journal without deleting or reclassifying it to unlock opening.

Observe exactly one request and the physical device. A successful HTTP response
alone is insufficient. Test lost responses, auth/server/rate-limit failures,
concurrent calls, journal-write failure and restart during uncertainty. Unresolved
commands must not be replayed; only authoritative current state confirms the
requested physical position. Keep any command result and physical observation
separate in the evidence.

The client supports opening in either environment only with the same safeguards.
Test both with simulated responses, including scope and opt-in denial. Production
field acceptance additionally requires the actual HA API deployment. Do not send a
live opening command as a negative test. A positive opening field test requires
an authorized supervised window and must use only the explicit
**Open water** button or `button.press` targeting that button. Inspect the actual
device after the one-shot request; HTTP acceptance is not physical confirmation.
Stop if physical state or site conditions become uncertain. This document records
the required acceptance work, not a completed installation or field test.

## Safe evidence

Public fixtures use synthetic identifiers and example-domain addresses.
Never publish tokens, passwords, real customer/device IDs, serial numbers,
locations, raw API responses or water-use history. Review diagnostics before
sharing. Keep detailed field records private; publish only sanitized results.
Suspected vulnerabilities follow [Security](../SECURITY.md).
