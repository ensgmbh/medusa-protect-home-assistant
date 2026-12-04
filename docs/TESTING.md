# Testing Medusa Protect for Home Assistant

The release process combines automated checks, actual Home Assistant runtime
checks and separately authorized physical-device acceptance. Each result must
identify the package or revision tested. A passing simulation does not prove
physical valve movement.

## Repository checks

Use the Python version declared in the workflow:

```sh
python scripts/verify.py
python -m unittest discover -s tests -v
python -m ruff check .
python -m ruff format --check .
```

The suite covers environment separation, setup and reauthentication, token
rotation, discovery, units and timestamps, unknown states, polling and rate
limits, diagnostics, command safety, persistence and release-export boundaries.
Tests use synthetic data and mocked APIs; they do not send production commands.

HACS and Hassfest run as separate GitHub Actions. A release must have passing
checks without ignored validation rules. Review the actual run for the release
commit instead of relying on an earlier green status.

## Exact release package

When packaging or its boundaries change, also run:

```sh
python -m unittest discover -s tests -p test_release_export.py -v
python scripts/export_release.py ../medusa-ha-release-review
```

The destination must not exist. Inspect its `EXPORT_MANIFEST.json` and confirm
all file and ZIP checksums. Only explicitly named files are exported. Review
customer documents, images and source history for private material, then run
the normal checks again inside the exported `repository` directory.

## Home Assistant runtime

Verify the declared minimum Home Assistant version and the current stable
version using the exact candidate. Keep offline smoke tests separate from
real account and device acceptance. Include:

- Clean installation, setup, restart and version identification.
- Device discovery and account/environment separation.
- Options, independent device permissions, token refresh and reauthentication.
- Entity availability, translations, identifiers and preserved history on upgrade.
- Missing or stale measurements, consumption throttling and recovery after its
  cooldown without disabling unrelated monitoring.
- Supported removal behavior and preservation of unresolved command records.

Check the real production API version and response contract separately. A
public HTTP 200 response or a passing mocked API test is not evidence that a
customer can authenticate, access their device or confirm a physical action.

## Valve behavior

### Automated failure-path coverage

Test both directions and their independent permissions, including direct
`button.press` calls. Include stale/offline data, absent opening scope, active
leak state, concurrent requests, rejection, response loss, malformed responses,
rate limiting, persistence failure and restart during an unresolved action.

Both actions must stay blocked while either direction has an unresolved request.
Persist the reservation before sending, never replay a command, and reconcile
only the exact stored request under the same verified customer and environment.
Never erase a journal, replace an unknown request or infer success from a queued
or delivered response.

### Supervised physical acceptance

A real command requires authorization for the exact device, safe site conditions
and a person who can verify the water supply and intervene. Do not use a real
installation for a negative or destructive fault-injection test.

For each authorized direction, submit one explicit action, observe the progress
and device confirmation, then obtain the independent physical observation.
Record request outcome and physical result separately. Verify the final intended
valve position. Stop if the installation or outcome becomes uncertain.

Later changes need validation proportionate to their behavior. A documentation
change does not require another physical action; command, identity, persistence
or confirmation changes need explicit review of which acceptance evidence still
applies.

## Evidence and reporting

Retain detailed field-test records privately. Public summaries must not reveal
customer names, email addresses, real identifiers, serial numbers, locations,
tokens, passwords, raw responses or personal consumption history.

Use the [security policy](../SECURITY.md) for suspected vulnerabilities.
Record unresolved failures and compatibility limits explicitly; do not label a
release as fully tested based only on package validation or a single happy path.
