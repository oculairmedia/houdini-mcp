# Security policy

## Supported versions

Security fixes are considered for the latest release and the current `main` branch. Older releases are not guaranteed fixes; update to the latest release before reporting where practical. This is not a commitment to a response or patch timeline.

## Reporting a vulnerability

Please do not file a public issue for an undisclosed vulnerability. GitHub private vulnerability reporting is currently disabled for this repository, and no alternative private reporting channel has been verified. Please avoid publishing exploit details or secrets while a private channel is arranged. Repository maintainers should enable private vulnerability reporting under GitHub security settings; once enabled, use the Security tab's **Report a vulnerability** button.

Include affected versions, impact, prerequisites, and minimal reproduction steps. Redact credentials, personal data, scene files, and infrastructure details. Test only systems you own or are authorized to test. Allow time for investigation and coordination before public disclosure; do not access or modify others' data.

## Deployment boundary

This server can execute Houdini Python and interact with the connected Houdini instance. Treat clients and network access as trusted; avoid exposing the service to untrusted networks. Review configuration and protect credentials and scene data.
