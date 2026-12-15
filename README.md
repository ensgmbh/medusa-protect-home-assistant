![Medusa Protect](custom_components/medusa_protect/brand/icon.png)

# Medusa Protect for Home Assistant

**Water intelligence, in your smart home.**

[Deutsch](README.de.md) · **English**

Bring Medusa's water monitoring into the dashboard you use every day. See the
reported leak and valve state, follow water pressure, temperature and daily
consumption, and open or close your water supply with separate, deliberate controls.

![Medusa Protect for Home Assistant — monitor, understand, control](docs/images/medusa-home-assistant.svg)

[**Installation guide**](docs/CUSTOMER_GUIDE.md#installation) ·
[**Download a release**](https://github.com/ensgmbh/medusa-protect-home-assistant/releases) ·
[**Medusa Support**](https://support.medusa-protect.com)

## Your water system at a glance

| Monitor | Understand | Control |
| --- | --- | --- |
| Reported leak status and valve position | Water pressure in bar and temperature in °C | Separate **Shut off water** and **Open water** buttons |
| Device connection and data freshness | Daily consumption in litres | Permissions for each device and each action |
| The latest pressure-test result and its time | History in your Home Assistant dashboard | Request progress and device-confirmed outcomes |

Current leak status and the last pressure test are shown separately. A historical
passed test is not a statement about the current installation. Missing or stale
measurements remain unknown; they are never turned into a reassuring zero.

## Get started

You need **Home Assistant 2026.5.0 or newer**, a Medusa customer account with an
assigned device, and internet access. This is a Medusa cloud integration; no
MQTT broker or Modbus gateway is required.

1. Search for **Medusa Protect** in **Settings → Marketplace** on Home Assistant
   2026.11 or newer, or in **HACS** on Home Assistant 2026.5–2026.10.
2. Open the integration and install the latest stable release. Follow any restart
   prompt; with HACS, restart Home Assistant after downloading.
3. Open **Settings → Devices & services → Add integration → Medusa Protect**.
4. Keep **Production**, sign in with your Medusa customer account and check the
   device name and serial number.
5. Add the device's entities to your dashboard. Monitoring is ready; valve
   actions stay off until you explicitly enable them in **Configure**.

Medusa Protect is listed in the **HACS catalog**, also used by Home Assistant's
Marketplace. You do not need to add a custom repository. Medusa Protect remains a
separately installed integration, not part of Home Assistant Core.

Already using Medusa Protect? Keep your existing integration and device setup.
The [complete guide](docs/CUSTOMER_GUIDE.md) covers installation, dashboard layout,
valve permissions, updates and troubleshooting.

## Clear status. Deliberate control.

**Shut off water** closes. **Open water** opens. Each action needs its own
permission for the intended device. Opening also requires permission on your
Medusa account and a current state suitable for opening.

A request first shows its progress. **Confirmed by device** appears only after
the device has confirmed the requested final position. A queued or delivered
request is not a confirmed movement. An unclear outcome blocks further actions
until it is resolved; the integration does not automatically resend a command.

The valve sensor shows the reported position independently of command progress.
Setup, restart, reconnection and updates do not send valve commands. The
integration complements the Medusa device and app; it does not replace the
installation's protection or an on-site check when the outcome is uncertain.

## Data with context

- **Device polling:** every 2 minutes by default.
- **Consumption polling:** every 30 minutes by default, respecting service limits.
- **Measurement timing:** polling reads the latest Medusa cloud data. It does not
  force a new measurement; regular measurements can arrive hourly.
- **Cloud connection:** internet access is required for Home Assistant readings
  and commands. There is no local or offline device connection.

Daily consumption is a total, not instantaneous flow. Details of timestamps,
unknown values and additional backend-dependent entities are in the
[entity reference](docs/CUSTOMER_GUIDE.md#entity-reference).

## Privacy and support

Your password is used to sign in and is not saved by the integration. Home
Assistant stores its dedicated session tokens locally. Protect your Home
Assistant installation and backups, and review diagnostics before sharing them.
See [data and privacy](docs/CUSTOMER_GUIDE.md#data-and-privacy).

For account, device or installation questions, contact
[Medusa Support](https://support.medusa-protect.com). For a reproducible integration
issue, use [GitHub Issues](https://github.com/ensgmbh/medusa-protect-home-assistant/issues).
Report vulnerabilities through the [private security channel](SECURITY.md).

[Release notes](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) ·
[Testing](docs/TESTING.md) · [Apache-2.0 license](LICENSE)
