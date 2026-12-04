# Medusa Protect for Home Assistant

**English** | [Deutsch](README.de.md)

See your Medusa devices, water pressure, water temperature and daily water use in Home Assistant.

> **Private candidate 0.1.0-beta.11, not publicly released.** Customer release remains
> pending production API acceptance and real-device field tests. HACS default
> listing is a separate later step. Local tests
> with simulated responses do not establish live operation.

Requires **Home Assistant 2026.5.0 or newer**, internet access and a Medusa account
with a device in the selected environment. This is a `cloud_polling` integration
using the dedicated customer-scoped API, without a local connection to the device.

## Get started

There is no public download yet. Install only the reviewed private package:
copy `custom_components/medusa_protect` into the Home Assistant configuration
directory and restart Home Assistant. Retain your working installation and
Home Assistant backup before an update.

After the public release is announced, the intended HACS installation is:

1. In HACS, open **Custom repositories** from the menu.
2. Add `https://github.com/ensgmbh/medusa-protect-home-assistant` with type
   **Integration**.
3. Download **Medusa Protect**, restart Home Assistant, then complete setup below.

These are the planned release instructions, not a currently available public
download or a claim that Medusa is in HACS's default catalog.

1. Open **Settings → Devices & services → Add integration → Medusa Protect**.
2. Choose **Development** for an agreed development test, or **Production**
   for the production account. Accounts and devices are separate in each.
3. Enter the corresponding Medusa email and password. The integration uses
   the password to sign in; it does not save it.
4. Open the integration's device list and match serial numbers to your intended
   hardware. All devices belonging to the signed-in customer are discovered.
   A missing device needs its account assignment corrected; another device is
   not a substitute.

An entry keeps its environment during reauthentication. Add a separate entry
for the other environment; never copy tokens between them. Older entries need
a new login to the dedicated HA API. Mobile-app tokens are not reused.

## Your device at a glance

| Entity | Meaning |
| --- | --- |
| Water temperature | Reported water temperature in °C |
| Water pressure | Confirmed API field `last_pressure_mbar`, converted to bar; missing or stale measurements stay unknown |
| Last pressure test | Passed, failed or inconclusive; unknown without a confirmed result |
| Last pressure test – time | Completion time of the corresponding test, independent of the last API read |
| Water consumption today | Litres for the current day in Home Assistant's timezone |
| Total water meter | Raw device counter in litres, with observation time and meter epoch; it can reset and is not lifetime usage |
| Average flow – last completed hour | Allocated litres in the preceding completed UTC hour divided by 60; a historical estimate with interval boundaries, unknown for incomplete data |
| Connection | Provider-reported online, offline or unknown |
| Leak detected | Reported leak state; unknown never means no leak |
| Valve state | Read-only reported valve position; unclear data stays unknown |
| Data freshness | Reported freshness of device data |
| Last shutoff request | Status of the last command, not the current valve position; queued or delivered is not confirmed closure |
| Last opening request | Separate opening progress and journal status; a request never establishes the physical position |
| Last device update | Reported measurement timestamp; disabled by default |
| Shut off water | Explicit close button; requires opt-in and a fresh, confirmed device state |
| Open water | Separate button; requires its own device permission, session scope and current safe state |

Both environments have sixteen entity types per device: twelve sensors, two binary
sensors and two buttons. Actions remain unavailable without their requirements.
The previous valve entity is retained disabled for existing installations
so its history is preserved. It is replaced by the **Valve state** sensor and the
separate action buttons; no active Medusa valve service or toggle is provided.

Enable **Last device update** in entity settings when needed. Connectivity and
freshness are separate: old data alone does not establish that a device is offline.
Missing or unclear values stay unknown. A failed device read does not retain
an earlier safe leak or valve state as current.

The developers confirmed mbar as the unit; 1,000 mbar equal 1 bar. The new pressure
sensor requires a valid measurement timestamp and fresh telemetry. The last
pressure-test result is validated together with its completion timestamp.
It may predate current readings: a passed historical test never replaces the
current leak state. Unknown means no confirmed result is available. Room temperature,
Wi-Fi signal and alarm counts are not inferred. An empty consumption
response is unknown, not zero litres. Daily water use is an aggregate, not flow.

## Updates and valve actions

The two additional consumption sensors require the explicit HA API meter-epoch
contract and full-hour coverage metadata. Until the backend supplies these,
they remain unknown. The raw meter is never reconstructed from daily history.
It can reset; a decrease is accepted only with a new meter epoch and a later
reset observation. That observation does not identify an exact reset time or
prove a restart from zero, so this sensor does not create consumption statistics
for the Energy dashboard. Normal state history and data export remain available.
The hourly average is a retrospective estimate: volumes are allocated linearly
between meter observations, then divided by 60 for a fully covered hour.
It cannot show current taps or short peaks. Its interval, allocation method and
source timestamp are attributes; later corrections may update it. It has no
current-measurement statistics class.

Under **Configure**, device polling defaults to **120 seconds** (60–900 supported)
and consumption to **30 minutes**. Existing 15–60 minute settings remain readable;
combined daily/hourly queries run no faster than every 30 minutes and share a
maximum of four consumption requests per hour and device. Server cooldowns are respected.

The default is **read-only**. Under **Allow water shutoff for these devices**,
select only the intended device by name and serial number for an authorized,
supervised test under safe site conditions. The empty default allows no device.
Previous global permissions are not carried over. Other and newly discovered
devices remain disabled. The list contains only currently readable devices of
this account with a serial number; saving reloads the integration without sending
a command. Clear the selection to withdraw permission.
Use **Shut off water** on the intended device.
Automations use `button.press` targeting that button, with the same opt-in,
current-state and command-journal checks. An action is unavailable unless its
device permission and current-state checks pass.

**Opening requires its own permission.** Select the intended serial number
separately under **Allow water opening for these devices**. The default is empty.
Shutoff permission and legacy global permissions never grant opening.
The session in the selected environment must explicitly contain
the `customer:valve:open` scope; older sessions without it continue to support
their existing reads and shutoff, but cannot open. Renew the session through
reauthentication when that account has received opening permission.
The opening choice requires a currently readable, identified online device,
fresh telemetry, a known valve position and an explicit no-leak state. Opening
performs a fresh preflight and never acknowledges a leak automatically. A server
rejection remains a rejection. Use **Open water** only for the authorized,
supervised test while this candidate remains private. Preparing the client for
Production does not establish that the Production API has been deployed or accepted.

The buttons are separate actions. Pressing **Shut off water** again never opens
the valve. There is no Medusa action for `valve.open_valve` or `valve.close_valve`.
Both buttons are blocked by an unresolved command in either direction or a
running request/check. An old unknown journal is preserved; changing options,
reloading or upgrading never clears it to permit an opposite command.

The separate request sensors show **Shutoff requested** or **Opening requested**,
**Checking confirmation**, then a confirmed or unconfirmed result. They expose
the action, progress, journal state and sanitized diagnostic category as separate
attributes. These describe the request; the valve sensor
continues to show only the reported physical position. Command checks run for a
limited period without resending the request. The additional device read for
confirmation waits at least 60 seconds after the last device read and respects
rate-limit cooldowns, so a physical-state update may take longer. Deliberate
new requests still require a fresh preflight; they never use cached
data to bypass that check.

Each request is submitted at most once. Acceptance does not mean the valve
has moved: current device state must confirm the requested position. After a timeout or restart,
an unresolved command stays uncertain while state is read; it is not automatically
submitted again. Do not repeat an uncertain command. Inspect the device through
the approved Medusa procedure.

After reauthentication, an existing journal can be checked with read-only GETs
under the same verified customer and API environment. Recovery uses only its
stored command ID or exact original idempotency key; it does not match another
command by time or valve position. The original session and action remain in the
journal. Unknown, timed-out, missing (404) or invalid responses keep both actions
blocked. The exact nine-field response and timestamp rules remain unchanged.

Setup, startup, recovery, option changes and reauthentication never send a valve
command automatically. This integration **does not replace** Medusa device
protection, the Medusa app, professional alarm handling or inspection on site.

## Troubleshooting

| Observation | Next step |
| --- | --- |
| Sign-in required | Sign in again to the same environment |
| Expected device missing | Check account/environment and ask Medusa to verify assignment |
| Unknown or unavailable state | Check freshness and the Medusa app; do not assume a safe state |
| Server unavailable or rate limited | Allow the retry/cooldown; repeated setup does not fix a backend outage |
| Shutoff outcome uncertain | Inspect the physical valve through the approved process; do not retry automatically |
| Opening unavailable | Check the selected environment, separate serial-number permission, session scope, current no-leak state and unresolved commands |

Remove an entry through **Settings → Devices & services**. The integration attempts
to revoke its own HA session and removes its local session data. Offline removal
can finish without confirmed server revocation. Normal reloads do not revoke the
session. Home Assistant history is not erased.
An unresolved valve-command journal is retained locally even when the entry is removed.
Have the outcome reviewed before removing that history; do not delete it to bypass
an unresolved request. A confirmed historical request does not establish the
valve's current position.

## Privacy and support

Home Assistant stores email, customer/session identifiers and access/refresh
tokens locally, including a private `.storage` file. Valve requests also have
a private local journal so uncertain commands survive reloads without replay.
Protect Home Assistant and
its backups; do not share these files. Credentials go only to the selected fixed
HTTPS environment; redirects are blocked. Passwords, tokens and complete API
response bodies are not logged. Diagnostics omit credentials, account/device
identities and water-use values. Review them before sharing.

Private pilot feedback goes to the Medusa project team. For device problems,
leaks or an uncertain physical valve state, use
[Medusa Support](https://support.medusa-protect.com). Report vulnerabilities
privately through [Security](SECURITY.md).

[Changelog](CHANGELOG.md) · [Testing](docs/TESTING.md) ·
[Contributing](CONTRIBUTING.md) · [Apache 2.0 license](LICENSE)
