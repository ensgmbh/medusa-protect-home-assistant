# Medusa Protect — Home Assistant guide

**English** · [Deutsch](CUSTOMER_GUIDE.de.md) · [Overview](../README.md)

[Installation](#installation) · [Setup](#connect-your-account) ·
[Installation FAQ](#installation-faq) ·
[Dashboard](#build-your-dashboard) · [Valve controls](#valve-controls) ·
[Entities](#entity-reference) · [Troubleshooting](#troubleshooting) ·
[Updates](#updates-and-recovery) · [Privacy](#data-and-privacy)

## Before you begin

- Home Assistant **2026.5.0 or newer** with a current backup.
- An installed Medusa device assigned to your Medusa customer account.
- The email address and password you use for that account in the Medusa app.
- An internet connection from Home Assistant to the Medusa cloud.
- An administrator account in Home Assistant for installation.
- The built-in Marketplace on Home Assistant 2026.11 or newer, or
  [HACS](https://www.hacs.xyz/docs/use/) on Home Assistant 2026.5–2026.10.
  Manual installation requires access to the Home Assistant configuration directory.

Home Assistant connects to the Medusa cloud using a dedicated customer session.
It discovers that account's devices. No Operations account, local gateway,
MQTT broker or inbound port forwarding is required for this integration.
These requirements describe the Home Assistant connection, not a complete
firewall specification for the installed water device.

## Installation

### From the catalog (recommended)

Medusa Protect is listed in the HACS catalog. No custom repository URL is needed.
The name of the catalog screen depends on your Home Assistant version:

| Home Assistant version | Open |
| --- | --- |
| 2026.11 or newer | **Settings → Marketplace** |
| 2026.5–2026.10 | **HACS** from the sidebar; install HACS first if it is not present |

1. Open the catalog for your version. If prompted on first use, review and accept
   the community-content notice.
2. Search for **Medusa Protect**. If using filters, show **Integrations** and
   include projects that are not installed yet.
3. Open Medusa Protect and install the latest stable release. Its repository is
   `ensgmbh/medusa-protect-home-assistant`.
4. With HACS, restart Home Assistant after downloading. The Marketplace can open
   setup directly; follow a restart prompt if one is shown.
5. Continue with [account setup](#connect-your-account).

The [Home Assistant Marketplace guide](https://www.home-assistant.io/integrations/marketplace/)
explains the catalog introduced in Home Assistant 2026.11. Medusa Protect remains
a separately installed integration maintained by Medusa, not part of Home
Assistant Core.

### Manual installation

1. Open the [release page](https://github.com/ensgmbh/medusa-protect-home-assistant/releases)
   and download the integration ZIP attached to the chosen stable release.
2. Extract its `custom_components/medusa_protect` directory into your Home
   Assistant configuration directory. The resulting path must be
   `<config>/custom_components/medusa_protect/manifest.json`.
3. Check that there is no second nested `custom_components` directory.
4. Restart Home Assistant and continue below.

Use a release asset, not a mixture of files from different versions.

### Installation FAQ

**Do I still need to add a custom repository?**
No. Search for Medusa Protect directly in the catalog described above.

**I already installed Medusa Protect through a custom repository. Do I need to start again?**
No. Keep the existing Medusa entry, devices, dashboards and permissions. Update
through your existing installation method. When upgrading to Home Assistant
2026.11 or newer, the Marketplace takes over existing HACS installations. Do not
remove the Medusa entry or its stored data just to change the installation route.

**Does the listing mean Medusa Protect is built into Home Assistant Core?**
No. It is separately installed and maintained by Medusa. Catalog availability
does not imply Home Assistant certification or support for the integration.

**Does it work without the internet?**
Home Assistant needs the Medusa cloud to read measurements and send commands.
The catalog listing does not add a local MQTT or Modbus connection.

## Connect your account

1. Open **Settings → Devices & services → Add integration**.
2. Search for **Medusa Protect**.
3. Keep **Production** for a normal Medusa customer account.
4. Enter your Medusa email address and password. The integration does not save
   the password; it stores its dedicated session tokens locally.
5. Open the discovered device and check its name and serial number.

The integration starts with monitoring enabled and both valve actions disabled.
Saving setup or options does not move the valve.

**Development** is a separate environment for agreed development tests.
It has separate accounts and devices. Reauthentication keeps the original
account and environment. Do not select another environment to work around an
unavailable service or copy app tokens into the integration.

If the expected device is missing, verify its account assignment in the Medusa
app and contact [Medusa Support](https://support.medusa-protect.com). Another
discovered device is not a substitute for the intended hardware.

## Build your dashboard

Open the Medusa device under **Settings → Devices & services**, then use
**Add to dashboard** for the entities you want to display. Home Assistant's
standard cards are sufficient; no additional dashboard extension is required.

A useful layout has three areas:

| Area | Suggested entities |
| --- | --- |
| Current condition | Leak detected, Valve state, Connection, Data freshness |
| Measurements and history | Water pressure, Water temperature, Water consumption today, Last pressure test, Last pressure test time |
| Water controls | Current shutoff request, Current opening request, Shut off water, Open water |

Keep the current leak state beside the last pressure-test result and its time.
They answer different questions and should not be combined into one green
“All clear” indicator. Add a confirmation prompt to control cards if you want
an extra deliberate step before pressing a button. Device permissions and
command checks apply regardless of the card used.

Names and entity IDs depend on your device and previous Home Assistant setup.
Select the entities from your own device instead of copying another customer's
IDs. A device's serial number helps identify it; avoid sharing it publicly.

## Valve controls

### Enable only the intended actions

Under **Settings → Devices & services → Medusa Protect → Configure**:

1. Select the intended device under **Allow water shutoff for these devices**
   if Home Assistant should be allowed to close its water supply.
2. Select it separately under **Allow water opening for these devices** if
   Home Assistant should be allowed to open it.
3. Check the serial number and save.

Both lists start empty. New devices remain disabled until selected. Closing
permission never grants opening permission. To withdraw a permission, remove
the device from the corresponding list.

Opening also requires the appropriate permission on your Medusa account. The
device must be currently readable and online, with fresh data, a known valve
position and an explicit no-leak state. The integration checks the state again
before submitting a command. It does not acknowledge an alarm to allow opening.

### Send an action and read the outcome

Use **Shut off water** to close and **Open water** to open. These are separate
buttons: pressing the shutoff button again does not open the valve.

| Request display | Meaning |
| --- | --- |
| Shutoff requested / Opening requested | The action has been initiated; movement is not yet confirmed |
| Queued / Delivered, unconfirmed / Checking confirmation | The integration is waiting for the device's final confirmation |
| Confirmed by device | The device confirmed the final position for that request |
| Rejected | The request was rejected |
| Timed out, unresolved / Outcome unknown / Not confirmed – review required | The result is not established; check the installation before further action |

The **Valve state** sensor separately shows the position reported by the device.
A previously confirmed request does not establish today's valve position.
Confirmation can take longer than the initial API response: command checks are
read-only and respect service limits.

Only one request is submitted for each explicit action. If its result is
uncertain, both directions remain blocked. Restarting, reconnecting or updating
does not resend it or remove that block. Check the Medusa app and, where needed,
the installation with someone on site. Contact Medusa Support if the outcome
cannot be established. Do not delete the entry or its journal to bypass a hold.

### Request history

The **Current shutoff request** and **Current opening request** entities describe
command progress, not a complete audit history. The integration persistently
keeps the newest request for each device. A resolved request may be replaced by
a later action in the other direction. After a restart, the older direction may
therefore display **No request**. This does not mean that action never happened.
Home Assistant's recorded entity history is separate.

### Automations

Home Assistant automations can use `button.press` targeting the separate Medusa
button. All device permissions, current-state checks and unresolved-command
protections still apply. The integration does not expose a generic valve toggle.

Plan actions for the real installation. In particular, do not automatically
open after a leak notification, network outage or restart. The integration
never opens or closes merely because it was installed, reloaded or reconnected.

## Entity reference

| Entity | Unit or states | Interpretation |
| --- | --- | --- |
| Water pressure | bar | Confirmed pressure measurement; missing or stale data is unknown |
| Water temperature | °C | Reported water temperature |
| Water consumption today | L | Total for the current day in Home Assistant's timezone |
| Leak detected | Leak / no leak / unknown | Current reported leak state; unknown is not no leak |
| Valve state | Open / closed / opening / closing / unknown | Device-reported position, independent of request progress |
| Connection | Online / offline / unknown | Reported device connectivity, separate from measurement age |
| Data freshness | Current / stale / unknown | Freshness reported for device data |
| Last pressure test | Passed / failed / inconclusive / unknown | Last confirmed test outcome |
| Last pressure test time | Timestamp | Completion time of that test, not the last API read |
| Last device update | Timestamp | Reported data timestamp; disabled by default |
| Current shutoff request | Request status | Current stored close request, subject to the request-history behavior above |
| Current opening request | Request status | Current stored open request, subject to the request-history behavior above |
| Shut off water | Button | Explicit close action; opt-in required |
| Open water | Button | Explicit open action; separate opt-in and account permission required |

A failed last pressure test remains a failed historical test even if the device
currently reports no leak. A passed test similarly cannot guarantee the current
condition. An unknown result means no confirmed test outcome is available.
The integration displays existing tests; it does not start a pressure test.

An empty consumption response means unknown, not zero litres. A failed device
read does not keep a previous safe leak or valve reading displayed as current.
No instantaneous flow, room temperature, Wi-Fi signal or alarm count is inferred.

### Additional consumption entities

**Total water meter** and **Average flow – last completed hour** are disabled by
default. The required data is not currently available from the production
service. These are not part of the current available feature set; leave them
disabled until Medusa announces support for your account.

When supported, the meter uses an observed device counter, not a sum of daily
history. It can reset and is not a guaranteed lifetime total. The hourly value
is a retrospective estimate for a fully covered hour, not instantaneous flow.
Neither currently provides an Energy-dashboard consumption statistic.

## Update intervals

| Data | Default | What an update means |
| --- | --- | --- |
| Device state and readings | 120 seconds | Read the newest stored data from Medusa |
| Consumption | 30 minutes | Read the day's aggregate and any available supported consumption data |
| Command confirmation | Bounded checks after an explicit action | Read the outcome without sending the action again |

Device polling can be set from 60 to 900 seconds. More frequent polling does not
force the water device to take a measurement. Regular measurement updates can
arrive hourly; use the data timestamp and freshness indicator to interpret them.

Combined consumption requests run no faster than every 30 minutes and are
limited to four attempts per hour and device. An older, lower configured value
does not bypass this limit. A server cooldown may delay a read further and is
retained across Home Assistant restarts. A consumption limit affects consumption
values while device monitoring remains separate; actions still need all their
normal prerequisites.

## Troubleshooting

### Automatic reconnection

The integration renews its Medusa session automatically. If the Medusa service
supports recoverable renewal, temporary communication failures are retried with
increasing delays, including after a Home Assistant restart. Keep the existing
integration and its private storage files. During an outage, unavailable values
are not a current device or valve-state confirmation.

This recovery never replays a valve command and does not store your password.
An explicitly revoked session, expired credentials or an expired recovery window
still requires signing in again. With an older Medusa service, an uncertain
renewal outcome also requires sign-in; the integration cannot safely reuse a
possibly consumed login token.

| Observation | Next step |
| --- | --- |
| Medusa Protect is missing from the catalog | Search for Medusa Protect, clear category filters and include uninstalled integrations; check catalog/GitHub connectivity and allow the catalog to refresh |
| Medusa Protect is missing from Add integration | Confirm the download/installation completed, follow any restart prompt and reload the browser page; for manual installation also check the directory path |
| Sign-in fails | Check the Medusa customer credentials and selected environment; use the existing reauthentication flow when prompted |
| Expected device is missing | Check the account and device assignment with Medusa Support |
| Readings are unknown or unavailable | Check connectivity, freshness and the Medusa app; do not infer a safe condition |
| Consumption is unavailable while other data works | Allow the service cooldown to expire; repeated reloads do not shorten it |
| The valve button is unavailable | Check the separate device permission, current data and unresolved requests; opening additionally needs account permission and no-leak status |
| An action has no confirmed result | Check its request status and actual installation; do not automatically repeat or send the opposite action |
| Last pressure test says failed while leak state says no leak | These refer to different observations; review the test time and follow Medusa's device guidance |
| The older request direction says No request after a restart | The persistent journal holds the newest request per device; see Request history |

For an integration report, provide the integration version, Home Assistant
version, installation method, approximate time and a brief reproduction.
Review diagnostic downloads before attaching them. Do not post passwords,
tokens, account details, serial numbers, raw responses or personal usage history.

## Updates and recovery

1. Make a Home Assistant backup and read the target release notes.
2. Update through **Settings → Updates** for Marketplace installations, through
   HACS on older supported versions, or replace the integration directory with the complete
   runtime directory from the release asset.
3. Restart Home Assistant and check the integration version and intended device.
4. Review the current valve state and any existing request status. An update
   itself does not send an action.

Keep the last working package and backup. A downgrade must follow the target
release's compatibility notes: older versions may not understand a newer session
or request-journal format. Do not delete `.storage` files or restore an older
journal to clear an unresolved action. Contact Medusa Support before recovery if
an action is unresolved or compatibility is unclear. Version 1.0.0 cannot resume
an outstanding recoverable session renewal from 1.0.1. Let renewal finish or
contact Medusa Support before downgrading; keep the existing private storage.

## Data and privacy

The password is used only for sign-in and is not stored by the integration.
Home Assistant stores the account email, customer/session identifiers and access
and refresh tokens locally, including private `.storage` files. A separate local
journal preserves unresolved valve requests; a consumption store preserves
request budgets and cooldowns. Protect this data and your Home Assistant backups.

Credentials are sent only to the selected fixed Medusa HTTPS environment.
Redirects are rejected. Logs do not include passwords, tokens or complete server
responses. Downloadable diagnostics omit credentials, account/device identifiers
and water consumption values; review them before sharing.

The integration needs internet access to read Medusa data and submit commands.
A Home Assistant connection failure does not by itself prove a device fault.
Use the Medusa app and the installation's normal safety procedures as appropriate.

### Remove the integration

Remove its entry under **Settings → Devices & services**. The integration tries
to revoke its own Medusa session and removes local session data. If offline,
local removal may finish without confirmed server revocation. A normal reload
does not revoke the session.

An unresolved command journal is deliberately retained after removal. Have its
outcome resolved before removing that history. Removing the integration does
not move the valve. Existing Home Assistant history is retained according to
Home Assistant's own retention settings.

## Help

[Medusa Support](https://support.medusa-protect.com) handles account, device and
installation questions. [GitHub Issues](https://github.com/ensgmbh/medusa-protect-home-assistant/issues)
is for reproducible integration defects and feature requests.
[Security concerns](../SECURITY.md) have a separate private reporting route.
