# Changelog

This file records user-visible changes to Medusa Protect for Home Assistant.

## 0.1.0-beta.12 - Private candidate, publicly unreleased (2026-12-04)

- Require the explicit resettable meter contract, a valid meter epoch and its
  own current observation. Legacy counter fields remain unknown. Accept an
  observed decrease only in a new epoch, retaining hardware identity and
  chronology checks across temporary data gaps.
- Display the raw meter without generating lifetime/consumption statistics:
  an observed reset is not proof of a restart from zero. State history remains
  available. This replaces Beta11's unconfirmed lifetime-counter assumption.
- Accept a fully covered hourly average only when its linear allocation
  method is declared; expose it as a historical estimate, never live flow.
- No changes to authentication, device permissions, valve commands, journal
  recovery, or polling budgets. Backend rollout and live data acceptance are
  separate from this client preparation.

## 0.1.0-beta.11 - Private candidate, publicly unreleased (2026-11-18)

- Prepare a real cumulative water meter in litres, with its confirmed observation
  time. It requires the dedicated HA API's proposed lifetime-counter fields;
  existing deployments without those fields show unknown.
- Prepare average flow in litres/minute for the last completed UTC hour. Only
  an explicitly complete interval is accepted. The historical average exposes
  its boundaries and data timestamp; it is not an instantaneous measurement.
  Existing hourly responses without completeness metadata stay unknown.
- Share the daily/hourly consumption request budget, retain unknown gaps and
  expire the previous hour without manufacturing zero consumption.
- This optional read-only addition does not deploy a backend, alter device
  commands or change the existing production and supervised acceptance gates.

## 0.1.0-beta.10 - Private candidate, publicly unreleased (2026-11-16)

- Prepare the separate opening button and per-device configuration for both
  supported environments. Production no longer has a client-only opening ban;
  the server session must still grant `customer:valve:open` explicitly.
- Preserve separate opt-in, current-state preflight, one-shot commands and
  customer/environment-bound recovery. Unresolved commands still block both
  directions; no journal is reset and no command is sent by this update.
- Production API deployment and supervised field acceptance remain outstanding.
  This local candidate does not assert that Production currently serves the HA API.

## 0.1.0-beta.9 - Private candidate, publicly unreleased (2026-11-11)

- Allow read-only recovery of an existing command after reauthentication, bound
  to the same verified customer and exact API environment before and after each
  lookup, including token refresh. Use only the stored command ID or original key.
- Preserve the original session, action and key. No list/time/position matching,
  journal reset, valve command or replay is introduced by recovery.
- Keep unknown, timed-out, 404 and malformed responses blocked. The strict
  nine-field command schema and timestamp validation remain unchanged. Public
  release, production qualification and physical field acceptance remain pending.

## 0.1.0-beta.8 - Private candidate, publicly unreleased (2026-11-10)

- Add a separate **Open water** button only for Development. Opening starts
  disabled and requires its own per-device selection plus the documented
  `customer:valve:open` session scope. Existing read/shutoff sessions keep working.
- Recheck current online status, telemetry, known position and explicit no-leak
  state before opening. Production opening is unavailable. There is no toggle,
  automatic leak acknowledgement or command retry.
- Share unresolved-command and in-flight locks between opening and closing.
  Existing unknown journals survive upgrades and continue blocking both actions.
- Show separate opening/shutoff progress, journal status and sanitized diagnosis;
  physical position remains based on the device response, never optimistic.
- Preserve existing entity identities and history. Development exposes fourteen
  entity types; Production thirteen, without an opening button. The legacy valve
  platform stays disabled. No installation, live field acceptance or public/HACS
  release is established by this candidate.

## 0.1.0-beta.7 - Private candidate (2026-11-09)

- Show local shutoff progress separately from the reported physical valve state.
  Requesting or checking never means that the valve has physically closed.
- Follow an explicit shutoff with bounded, read-only command checks and a
  rate-aware device confirmation. Uncertain commands are never replayed.
- Add sanitized diagnostic categories for command failures, without response
  bodies, credentials or device identities.
- The button remains close-only; pressing it again never opens the valve.

## 0.1.0-beta.6 - Private candidate (2026-11-09)

- Replace account-wide shutoff permission with an explicit selection of devices
  by name and serial number. The default is empty; legacy global permissions
  never authorize a device and newly discovered devices remain disabled.
- Enforce the same per-device permission on buttons, direct service calls and
  immediately before command submission. Removed or unreadable devices fail closed.
- Redact the selected device identifiers from downloadable diagnostics.
- Preserve physical-confirmation, command-journal and no-retry safeguards.
  Saving options never sends a command. Valve opening remains unavailable.

## 0.1.0-beta.5 - Private candidate (2026-11-09)

- Add a water-pressure sensor using the developer-confirmed `last_pressure_mbar`
  contract, converted exactly to bar. Missing, invalid or stale measurements
  remain unknown; no fallback to the legacy unitless pressure field.
- Accept the verified API freshness value `current` as fresh telemetry while
  retaining the existing conservative treatment of missing or unknown states.
- Add the last confirmed pressure-test result and completion timestamp as
  separate sensors. Historical test outcomes never replace the current leak state.
  Missing or invalid results stay unknown, including when no confirmed test exists.
- Preserve existing identities, history and shutoff safeguards. No automatic
  valve action, valve opening or public release is introduced.

## 0.1.0-beta.4 - Private candidate (2026-11-03)

- Valve position is now a read-only enum sensor, separate from an explicit
  water-shutoff button. This removes generic valve controls that the Home
  Assistant frontend displayed even when valve features were disabled.
- Closing uses the button or `button.press`, with opt-in off by default and
  the existing fresh-state, customer-scope and durable-command safeguards.
  There is no active Medusa valve service and no opening action.
- Existing valve registry entries stay disabled to preserve their history.
  New devices receive six sensors, two binary sensors and one close button;
  last device update remains disabled by default.
- Production qualification, real-device approval and public HACS release
  remain outstanding. Existing beta.3 review artifacts are retained.

## 0.1.0-beta.3 - Superseded private candidate (2026-11-03)

- Optional water shutoff, disabled by default, with one command per explicit
  intent, durable restart protection and read-only outcome reconciliation.
- A queued or delivered command never becomes a successful valve indication.
  Valve opening remains unavailable.
- Explicit data freshness and shutoff-request entities, conservative handling
  of stale/null telemetry and separate measurement timestamps.
- German and English setup, options and action errors; existing entity identities
  are preserved. Pressure remains withheld pending a confirmed unit contract.
- Clean allowlist export for a future public repository and HACS submission.
  Field approval, production qualification and public listing remain outstanding.

## 0.1.0-beta.2 - Private, unreleased (2026-10-28)

- Dedicated Home Assistant login, rotating refresh, session revoke and customer
  read endpoints replace the legacy mobile API.
- Fixed Development/Production selection; separate account and device identities.
  Existing entries retain Production and require a new dedicated HA login.
- Read-only device preview: water temperature, daily consumption, last device
  update, connection, leak state and valve state. All valve actions are blocked.
- Pressure is withheld until its API unit is confirmed. Unsupported legacy
  entities are no longer created; missing or invalid telemetry stays unknown.
- Local contract and lifecycle tests do not replace authenticated Dev tests,
  customer-isolation tests or the still outstanding field-test approval.
- No public release, HACS distribution or production backend change.

## 0.1.0-beta.1 - Superseded private candidate (never released)

### Added

- Initial Medusa Protect cloud integration with a user-interface setup flow.
- Pressure, water and ambient temperature, daily and total consumption, Wi-Fi,
  connectivity, leak, alarm, valve-state, and freshness entities.
- Deliberate one-shot valve closing with read-only confirmation. Valve opening
  is not exposed in this public beta.
- Configurable polling intervals, privacy-filtered diagnostics, and complete
  English and German translations.
- Conservative public-beta polling defaults of 120 seconds for device data and
  30 minutes for daily consumption, with supported minimums of 60 seconds and
  15 minutes respectively.
- English and German public-beta documentation with an explicit cloud and
  valve-safety model.
- Contribution and private security-reporting guidance, structured issue forms,
  and a pull request checklist.

### Licensing

- Licensed the integration under Apache License 2.0. The license grants no
  trademark rights to the Medusa Protect name, product identity, or logos.

This section describes a release candidate. No public release is documented
until the heading receives its publication date.
