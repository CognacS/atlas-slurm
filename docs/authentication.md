# Login and saved sessions

`atlas login` checks Core and Grafana together. Core authenticates through the existing DigitalHub SDK and its token refresh; Grafana uses a separate session cookie. These are separate credentials behind one command, not interchangeable tokens.

## Start

Run **`atlas login` first**, before using Atlas commands. Configure the SDK endpoint/profile and required network access first. Valid sessions are reused; you do not repeat login before every command. Help, login and logout remain accessible without a session.

Login dependencies are included in a normal installation. From a checkout:

```sh
sh install.sh
atlas login
atlas login --status
```

Chromium is installed automatically in Playwright's browser cache when a new
interactive Grafana login needs it. The checkout installer can also prefetch it.
Python dependencies remain in an isolated tool environment. No environment activation is needed. See [installation](installation.md) for platform prerequisites and
manual/development installation. Distribution uses GitHub releases; PyPI publication is deferred.

Run `atlas login` in a terminal and complete FBK sign-in/MFA in the isolated browser. The browser closes before direct API checks. Repeating login reuses a valid saved session; `--status` and `--no-browser` never launch a browser. Status validates the connection rather than merely checking whether a credential exists locally.

```sh
atlas login --status --json
atlas login --no-browser
atlas logout
```

`logout` removes all Grafana credentials managed by this CLI on this machine, without requiring Core connectivity. It does not revoke server-side sessions, sign out FBK in other browsers, or remove SDK credentials. Provider logout/revocation is necessary for suspected compromise. Local deletion is not secure physical erasure.

## Automatic browser setup

A normal GitHub package installation includes Playwright. Before opening the
isolated login window, Atlas checks for the Chromium executable expected by the
installed Playwright version. If missing, it runs that environment's Playwright
installer once, downloading Chromium and required browser assets to the user
cache. Progress goes to stderr, preserving JSON output. Updates to Playwright
may require a new compatible browser build.

No download occurs for a valid saved session, `login --status`, `--no-browser`,
or remote-host monitoring that uses the existing host agent. Download failure
stops login with retry instructions; no credential is saved. The CLI does not
install Linux system libraries or use sudo. Graphical login still requires a
working display and the [platform prerequisites](installation.md#platforms-and-prerequisites).

## Core login reuse

Configure the SDK endpoint and profile first, as for other Atlas commands. Existing access/refresh tokens and PAT exchange remain SDK-managed; this CLI does not implement a second OAuth client or copy Core tokens to Grafana. When Core returns an authentication rejection and login is interactive, the CLI delegates to an installed official `dhcli --env <current-profile> login`, then reloads the SDK and checks that the endpoint/profile did not change. The official CLI owns its OAuth/PKCE flow and credential persistence. A network failure does not trigger browser login.

If `dhcli` is unavailable or no Core endpoint is configured, login stops with instructions. Install/configure the [official CLI](https://github.com/scc-digitalhub/digitalhub-cli) or supply a valid SDK profile using the SDK's supported mechanisms. The Python SDK 0.16 has token refresh/exchange but no browser-login entry point. The optional official executable is not installed automatically by pip. Environment/file precedence differs between tools, so validate the intended SDK profile. Core credentials retain the SDK's existing plaintext INI/environment storage policy.

Core and Grafana browser flows do not share a saved browser profile. A single password/MFA prompt across both services is not guaranteed. When Core is already valid, only Grafana may need browser login.

## Cross-platform credential storage

The default is `keyring`, using a supported OS-backed backend: Windows Credential Locker, macOS Keychain, or Linux Secret Service/KWallet. The CLI rejects unsupported/third-party fallback backends rather than silently accepting plaintext. An OS store may need an unlock or access prompt. Applications running as your user, device compromise and OS-store access policy remain relevant risks.

The saved secret contains only the Grafana cookie and its account/endpoint binding: authenticated Core username, SDK profile, Core origin, tenant namespace, monitoring origin and Grafana user ID. No password, full browser state, FBK cookie or SSO refresh token is saved. Account/endpoint-specific hashed keys prevent reuse under a different Core profile, account or server. Non-secret backend preferences and lock files live under `platformdirs`' user configuration directory for `slurm-atlas/auth` (platform-dependent; never `.atlas`).

Headless Linux may need a D-Bus session and a running/unlocked Secret Service or KWallet service. It must not be assumed to have a desktop vault. If no supported store is available, the command fails before browser login. On trusted POSIX machines, explicitly opt into a plaintext file if you accept that risk:

```sh
atlas login --storage plaintext
```

The storage choice is remembered per account/endpoint. Plaintext files require a user-owned private directory and file (directory 0700, file 0600), reject symlink reads, and use atomic replacement. Plaintext remains readable to the account, privileged processes and backups. Windows plaintext fallback is deliberately unsupported because POSIX modes do not establish Windows ACL protection; configure an OS vault instead. To change storage, first run `atlas logout`, then login with the new choice. No credentials are migrated silently.

## Identity, expiry and rotation

The CLI compares the username returned by authenticated Core `/api/auth` with the login returned by authenticated Grafana `/api/user`, exactly, and pins the Grafana user ID after first login. It does not trust decoded JWT claims or guess equivalence from similar names or email addresses. If the deployment uses different identifiers for the same person, it fails rather than saving an unverified association. Operator-supported mapping is then needed; there is no bypass flag. Username equality relies on the services' identity mapping and is not cross-issuer cryptographic proof.

The isolated proof was successfully run by the user: after closing the browser, direct Python requests authenticated and returned 42 quota samples and 11 inventory samples. Those are observations, not cluster constants. Subsequent live CLI checks confirmed saved OS-store session reuse and matching authenticated usernames. During subsequent investigation, a rejected token was renewed live without browser login, saved and reused by a fresh process. Configured maximum/inactivity lifetimes remain unexposed; a further natural timed automatic cycle after the fix remains to be observed.

Grafana controls inactivity, absolute lifetime, token rotation and downstream OAuth expiry. The CLI does not hardcode a deployment lifetime. It captures valid replacement Grafana cookies from responses, stores them, and marks the HTTP-client copy Secure. Per-account file locks serialize cooperating CLI requests and credential updates. These locks are local, not distributed across computers; copying a credential to other machines can create rotation/revocation issues. Grafana 13 rejects short-lived tokens when rotation is due. On its structured rotation response or the deployed generic Grafana 401 envelope, the CLI renews its own session through a same-origin HTTPS POST to /api/user/auth-tokens/rotate and retries the original read once. The replacement is saved before retry. Explicit revocation, 403, unrelated/malformed errors, redirects or repeated failure do not trigger loops. A credential the server cannot renew still requires browser login. There is no background refresh daemon or retained FBK refresh token.

Server 401/403 responses that remain after the bounded renewal handling are reported as session/access rejection, not zero capacity. A 403 can indicate revoked permissions rather than expiry; repeating login cannot grant permissions. Redirects, invalid replacement-cookie scope/expiry/HttpOnly attributes and unexpected identities fail closed. Browser-cookie presence itself is not proof of a renewable full session. No infinite login retry loop is used. Network failures remain errors.

The deployed Grafana cookie lacks Secure. The browser blocks plaintext HTTP requests and the client enforces HTTPS, certificate validation, exact origin and a Secure cookie copy; the CLI warns. This mitigation does not repair other browsers or server configuration. See the [security guide](security.md).

## Current integration boundary

The shared packaged monitoring client and session manager are available to monitoring command implementations. `atlas login` and `--status` already reuse them and verify direct metric queries. Job, build, storage and job-inspection commands continue to use the SDK without requiring a Grafana session. The implemented [sinfo partition/quota table](sinfo.md) uses the shared saved-session manager. `sinfo --capabilities` and `--type cpu` retain the SDK-only view. Other job, build and storage operations do not acquire a separate monitoring session.

For future monitoring commands, reuse `monitoring_session(core, interactive=...)`; do not read credentials or implement refresh in each command. Noninteractive processes must never initiate browser login. Interactive prompts belong to the CLI entry point. The standalone proof remains available for diagnosis and never saves a credential.

References: [SDK source](https://github.com/scc-digitalhub/digitalhub-sdk), [official CLI login](https://github.com/scc-digitalhub/digitalhub-cli/blob/main/handlers/auth/login.go), [keyring backends and headless Linux](https://keyring.readthedocs.io/en/stable/), [Grafana session lifetime and rotation](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/).

## Terminal output

Login and status use concise human-readable output by default. Login shows Core connection progress, a browser instruction only when needed, account verification and the storage used. A reused session ends with `Already logged in.`; a new one ends with `Logged in. Future commands will reuse this session.` Plaintext storage is identified explicitly.

`atlas login --status` shows a service/status table and either account/storage information or an instruction to run login. If Core needs authentication, Grafana is shown as Not checked. No browser is opened. Quota/inventory diagnostic counts remain available in `--json` output, rather than routine terminal messages. Both `atlas --json login --status` and `atlas login --status --json` are supported.

Colors appear only on interactive terminals; `NO_COLOR` or `TERM=dumb` disables them. Redirected output contains no ANSI color escapes. Symbols fall back to ASCII on encodings that cannot represent them. Browser instructions and warnings go to stderr so JSON stdout remains parseable. The standalone proof retains detailed diagnostic messages for troubleshooting.

## One login command for local use and the host

Run this on your local computer:

```console
atlas login
atlas login --status
```

When a project/image/workspace is selected, the CLI automatically finds your READY
host for that workspace. It checks both local and host monitoring, reuses every
valid session and connects only the missing side. Without a matching ready host,
it retains the ordinary local-only login. Commands inside a host use its existing
in-memory agent and do not initiate another host login.

An explicit choice is also available:

```console
atlas login --host login
atlas login --host login --status
```

Replace `login` with the host's name or ID. This connects both local and host
monitoring too. `--storage` selects only the local credential backend; the host
always keeps its cookie in memory. `--status` and `--no-browser` never open a
browser. Status distinguishes Core, local Grafana and host Grafana. In combined
JSON output, `monitoring` is the overall result, while `local_monitoring` and
`host_monitoring` expose each side independently.

If both sides need login, one isolated browser sign-in establishes two independent
Grafana sessions. The browser retains temporary FBK SSO state between them; only
the first Grafana cookie is removed, and the same-origin **Sign in with FBK account**
link is selected automatically for the second session. Password/MFA entry remains
manual, and provider policy can still require another challenge. All temporary
browser/IdP state is discarded before credential handoff. No normal browser
profile, SSO cookie or FBK refresh token is exported or saved.

The CLI verifies that the two cookies identify different server-side Grafana
sessions before storing either of the new pair. The local session uses the normal
credential store and rotation locks. Only the distinct host cookie crosses pinned
SSH stdin into its private memory agent; it never enters arguments, environment,
shared files, S3 or persistent HOME. Core remains SDK-managed. Local and host Core
usernames/units and their Grafana account are verified independently.

If local is already connected and the host is not, the local session is reused
and only the host needs browser sign-in. A saved Grafana cookie alone does not
supply the earlier browser's discarded FBK SSO session. Likewise, a valid host is
retained when only local needs login. If no host existed during an earlier local
login, rerun `atlas login` after starting one; it will reuse local credentials.

The host agent serializes metric reads and rotation. SSH/VS Code disconnects do
not discard it, but replacing the container does. Server expiry/revocation can
also require a new login; ordinary supported rotation is automatic. No deployment
lifetime is hardcoded. If host setup loses acknowledgement after local login,
local remains connected; check `atlas login --status` before retrying.

`atlas logout` removes local credentials. `atlas logout --host NAME` clears the
host credential; inside a host, plain `atlas logout` clears that host's memory
agent. These operations do not revoke server-side sessions. Use provider session
revocation for suspected compromise. A READY host and its local SSH identity are
required; no additional CPU job or administrator access is needed.
