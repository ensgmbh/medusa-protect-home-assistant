# Security policy

Medusa Protect for Home Assistant handles customer authentication tokens,
customer-scoped device data, and commands for a physical water valve. Please
report security concerns privately and provide only the information needed to
reproduce the issue.

## Supported versions

During the public beta, security fixes are applied to the latest published beta
and the current default branch. Older prerelease builds may not receive a
separate fix. Confirm the affected integration version in every report.

## Reporting a vulnerability

Use GitHub's **Private Vulnerability Reporting** for this repository:

1. Open the repository's **Security** tab.
2. Select **Advisories**.
3. Select **Report a vulnerability**.

If that option is not visible, do not open a public issue containing sensitive
details. Use the official [Medusa Protect contact page](https://www.medusa-protect.com/#kontakt)
to request a private security-reporting channel without including exploit
details in the initial message.

Include, when relevant:

- the affected integration and Home Assistant versions,
- installation method,
- impact and affected functionality,
- minimal reproduction steps,
- sanitized logs or diagnostics,
- whether the issue involves authentication, customer separation, diagnostics,
  or valve commands.

Never include a password, access token, refresh token, full customer record,
real device identifier, location, or water usage history.

## Security-sensitive areas

Reports are especially helpful for problems involving:

- exposure or persistence of credentials and tokens,
- access to a device outside the authenticated customer account,
- unsafe or repeated valve commands,
- execution of opening or closing without the required device permission,
  session scope or current-state checks, including a toggle or an automatic
  lifecycle command,
- bypassing an unresolved command or deleting its journal to enable another
  action,
- personal data in logs or diagnostics,
- authentication or reauthentication failures with security impact.

## Coordinated disclosure

Please allow the maintainers to investigate and prepare a fix before publishing
technical details. The maintainers will use the private advisory to coordinate
status and disclosure with the reporter. No response-time guarantee is made in
this public-beta policy.

For an active leak, water damage, or an uncertain physical valve state, use the
Medusa app guidance and the official support route immediately. A security
report is not an emergency response channel.
