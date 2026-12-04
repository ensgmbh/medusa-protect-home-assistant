# Security policy

Medusa Protect for Home Assistant handles customer authentication, device data
and deliberate commands for a physical water valve. Please report security
concerns privately and share only the information needed to investigate them.

## Supported versions

Security updates target the latest stable release. The default branch may
contain work for the next release and is not a substitute for a published
stable version. Older releases do not receive a separate support commitment;
include the exact affected version in your report.

## Report a vulnerability

Use this repository's **Security → Advisories → Report a vulnerability** option
for GitHub Private Vulnerability Reporting.

If that option is unavailable, contact
[Medusa Support](https://support.medusa-protect.com) to request a confidential
security-reporting channel. Do not put exploit details or sensitive information
in the initial request or a public GitHub issue.

Useful information includes:

- affected integration and Home Assistant versions;
- installation method and affected functionality;
- impact and minimal reproduction steps;
- sanitized logs or diagnostics;
- whether authentication, account separation, data disclosure or valve control
  is involved.

Never include passwords, access or refresh tokens, full customer records, real
device identifiers, locations or personal water-use history. Use synthetic
examples wherever possible.

## Areas of particular interest

- Credentials or tokens exposed through storage, logs or diagnostics.
- Access to a device outside the authenticated customer account.
- Opening or closing without the required device permission, account permission
  or current-state checks.
- Repeated or automatic valve commands after a timeout, restart or reconnect.
- Bypassing an unresolved command or removing its journal to permit another action.
- Incorrectly presenting unknown, stale or unconfirmed data as a safe state.
- Authentication or reauthentication failures with a security impact.

## Coordinated disclosure

Please allow the maintainers to investigate and prepare a fix before publishing
technical details. Use the private advisory to coordinate reproduction, updates
and disclosure. Published fixes are described in the release notes.

For an active leak, water damage or an uncertain physical valve state, follow
the Medusa app guidance and the installation's normal safety procedure. A
GitHub issue or security report is not an emergency response channel.
