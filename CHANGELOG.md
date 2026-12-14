# Release notes

User-visible changes to Medusa Protect for Home Assistant.

## 1.0.2 — 2026-12-14

- Reuse Home Assistant's loaded time zone when updating daily consumption and
  targeted device readings, avoiding time-zone file access on the event loop.
- Pass the same time-zone object through the consumption client and parser so
  local-day totals retain the correct boundaries during daylight saving changes.

No breaking changes, new entities or backend update are required. Authentication,
valve permissions and command confirmation behavior remain unchanged.

## 1.0.1 — 2026-12-07

- Automatically recover interrupted session renewal when the Medusa service
  advertises the supported recovery protocol. The outstanding renewal survives
  reloads and restarts and uses the same request identity; it never creates
  repeated valve commands.
- Preserve the session after a proven connection failure before a legacy
  renewal request was sent. Unknown legacy outcomes still require sign-in.
- Back off between recovery attempts, respect server cooldowns and require
  personal sign-in for revoked or expired sessions.
- Report privacy-filtered authentication failure categories and HTTP status
  separately, without passwords, tokens or pending request identifiers.

Full lost-response recovery requires the matching Medusa service capability.
Existing accounts keep their device identities, permissions and valve history.
Version 1.0.0 cannot resume an outstanding recoverable renewal. Let it finish or
contact Medusa Support before downgrading; never delete private storage to force
a reset. The valve-command journal remains unchanged.

## 1.0.0 — 2026-12-04

The first public release brings Medusa water monitoring and deliberate valve
control to Home Assistant, with English and German setup and documentation.

### Monitoring and entities

- Device discovery for the signed-in Medusa customer account.
- Water pressure in bar, water temperature in °C and daily consumption in litres.
- Separate displays for reported leak status, valve position, connectivity and
  data freshness.
- Last confirmed pressure-test result and completion time, kept separate from
  the current leak state.
- Unknown or stale readings remain unknown; empty consumption is not reported
  as zero.

### Valve behavior

- Separate **Shut off water** and **Open water** buttons, each disabled until
  explicitly permitted for the intended device.
- Opening also requires the Medusa account's permission and a suitable current
  device state, including an explicit no-leak indication.
- Request progress is separate from the reported valve position. Device
  confirmation is required for a confirmed result.
- Durable command protection across reloads and restarts. An unresolved request
  blocks both directions and is never automatically replayed.
- Request sensors describe the newest stored request per device, not a complete
  command history.

### Authentication and privacy

- Dedicated customer sessions with token refresh and reauthentication.
- Production is the default for new accounts. Existing entries keep their
  selected environment.
- Passwords are used for sign-in and are not saved by the integration.
- Privacy-filtered diagnostics and a documented confidential security-reporting route.

### Updates and reliability

- Device polling defaults to 120 seconds; consumption polling defaults to
  30 minutes.
- Consumption budgets and server cooldowns persist across restarts.
- A consumption-only rate limit leaves device monitoring separate and shows
  unavailable consumption honestly.
- Installation, restart and reconnection do not send valve commands.

### Compatibility and migration

- Requires Home Assistant 2026.5.0 or newer.
- Distributed as a HACS custom repository and a manual integration ZIP.
- Existing entity identities and history are retained. Earlier valve entities
  remain disabled; separate buttons provide the supported controls.
- Older global valve permissions do not grant the new per-device permissions.
- Preserve existing session and command-journal files during updates. There is
  no earlier public stable release as a downgrade target for this initial release.

### Known limitations

- Internet access is required. There is no local, MQTT or Modbus connection.
- Polling reads stored cloud data and does not force a new measurement.
- No instantaneous flow is provided. Additional total-meter and completed-hour
  entities remain disabled by default; their required production data is not
  available in this release.
- The integration displays pressure-test results but does not initiate a test.
- This release does not establish a HACS default-catalog listing or inclusion
  in Home Assistant Core.
