# Login and saved sessions

Configure a valid DigitalHub Core/S3 profile and connect to the FBK network/VPN
first; see [connection setup](installation.md#connect-after-installation).
At the local Atlas prompt:

```text
login
login --status
```

`login` checks Core and connects Grafana monitoring. Complete FBK sign-in/MFA in
the separate Chromium window when asked. Chromium downloads automatically if it
is needed and missing. Your normal browser profile is not read.

`login --status` checks existing sessions without opening a browser. Valid saved
sessions are reused, so login is not required before every command. Run `login`
before using Atlas; help and authentication commands remain available for setup.

## Local and host monitoring

When your project/image/workspace has a ready owned host, the same `login` checks
both local and host monitoring and connects only missing sessions. A host created
later is checked at startup. To select a host explicitly:

```text
login --host login
login --host login --status
```

Local and host Grafana sessions are separate. The host keeps its own session in
a private in-memory agent; it does not receive your laptop's rotating cookie or
full browser/SSO profile. The provider may require another challenge. Run browser
login locally; remote terminals use the host's existing monitoring agent.

## Core login reuse

Core and S3 use the official SDK profile, normally selected in `~/.dhcore.ini`.
Atlas reuses valid SDK credentials. If delegated Core browser authentication is
needed, the optional official DigitalHub CLI must be installed. The Python SDK
does not supply a browser-login API. Follow the [official CLI setup](https://github.com/scc-digitalhub/digitalhub-cli#quick-start)
and [SDK credentials guide](https://scc-digitalhub.github.io/sdk-docs/0.16/reference/configuration/credentials/overview/).

A missing Grafana session limits capacity and unit-wide monitoring. Core-backed
SSH, submission and file access use Core authentication independently.

## Cross-platform credential storage

Local Grafana sessions use a supported OS credential store: Keychain on macOS,
or Secret Service/KWallet on Linux. Unlock or configure that store if saving
fails. WSL/headless environments may need additional setup. No automatic
plaintext fallback is used.

For an explicitly chosen private POSIX machine, plaintext storage is available:

```text
login --storage plaintext
```

This stores the Grafana cookie in a protected local file; encryption at rest is
not provided. Changing storage backend requires logout first. `.atlas/` stores
local choices and does not contain login secrets.

## Expiry and logout

Sessions can expire or be rejected by the server. Atlas performs bounded renewal
when supported; run `login` again when requested. A failed query is not reported
as zero GPU capacity, and login cannot grant missing project permissions.

```text
logout
```

Local logout removes this application's saved local sessions. To clear a host
session, use `logout --host login`. Clearing a client copy does not necessarily
revoke the server session. Do not copy cookies or tokens between machines.

## Terminal output

Login shows connection progress, browser instructions only when needed, and the
storage used. Status shows a service/status table. Use `--json` for automation.
Colors are disabled for redirected output, `NO_COLOR` or `TERM=dumb`.

See [monitoring session details](../reference/monitoring.md) and
[security](../reference/security.md).
