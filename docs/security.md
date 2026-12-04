# Security considerations and known limitations

This guide applies to the whole Atlas CLI, not just sinfo. It describes known risk areas, implemented protections and remaining limitations; it is not a security certification or an exhaustive list of every possible vulnerability. Atlas authorization, container isolation, network controls and storage policy remain the deployment's responsibility.

## Trust model

Use the CLI from a trusted local machine, Python environment and source checkout. Treat project members who can write job images, scripts or workspace/catalogue artifacts as trusted collaborators: workspace concurrency control is not a security boundary between mutually hostile project members. The CLI operates with your account's permissions and does not create an additional sandbox or independent access-control system.

Treat downloaded scripts, Dockerfiles, packages, models and checkpoint files as untrusted until reviewed. A Slurm script executes arbitrary shell commands; a Dockerfile executes build instructions; unsafe model/checkpoint deserialization can execute code in the job. CLI syntax validation does not make those programs safe.

## Authentication and credentials

### Existing Core/SDK authentication

The CLI reuses DigitalHub SDK configuration, credential storage, PAT exchange and token refresh. The official SDK/CLI normally use `~/.dhcore.ini` or configured environment variables. These credentials can grant access to jobs and data, and refresh/PAT credentials can extend access beyond one short-lived access token.

The existing INI storage is plaintext, not encrypted. Protect its permissions, device, backups and account. Environment variables can be inherited by child processes and exposed through debugging, process inspection, shell history or diagnostic dumps. Do not copy tokens into `.atlas`, Dockerfiles, batch scripts, command arguments, screenshots, issue reports or Git. Do not print the SDK's full credentials/configuration dictionary. This package does not migrate or encrypt pre-existing SDK credentials automatically.

SDK token refresh writes according to SDK policy. Multiple processes, copied environments and credential backups complicate revocation. Removing a local file or uninstalling this package does not revoke a remote token. Use the issuer's revocation/logout controls when compromise is suspected. MFA at login does not prevent misuse of a stolen already-authenticated token.

### Monitoring login and saved sessions

`atlas login` opens an isolated, non-persistent Chromium context when a new monitoring login is required. Complete FBK sign-in/MFA there. The CLI captures only the necessary Grafana session cookie for the expected monitoring origin, closes the browser, verifies the monitoring account against Core and saves the scoped credential using the selected storage backend.

It does not read your normal browser profile, automate password entry, save full browser/SSO state, export identity-provider cookies, or record browser tracing/video/screenshots. Browser sandboxing and HTTPS certificate validation stay enabled. The monitoring HTTP client restricts requests to the configured HTTPS origin, does not follow redirects, uses no SDK bearer token for Grafana, and disables implicit netrc credentials and environment proxy/CA overrides. Responses have time/size bounds. A rejected session may receive one bounded renewal request to Grafana's own-session rotation endpoint; that affects the current authentication session, not jobs, data or permissions.

The deployed Grafana cookie can lack the Secure attribute. The CLI warns, blocks plaintext HTTP in the isolated browser, and marks the Python HTTP-client copy Secure. This does not fix server configuration or protect the cookie in other browsers. Operators should enable Grafana's secure-cookie setting. See [cookie Secure semantics](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#secure).

A Grafana session cookie is a bearer credential. A stolen cookie can grant the session's permissions until expiry or revocation. HttpOnly and SameSite do not protect against a compromised privileged local process or replace origin restrictions in a Python HTTP client. Memory, swap, crash dumps, browser binaries, dependencies and backups remain relevant risks; Python strings cannot be guaranteed to be securely erased.

The default storage is a supported OS credential store. Plaintext file storage is an explicit POSIX-only opt-in, not an automatic fallback. Credentials are bound to account and endpoint; local locks coordinate refresh/rotation. Expiry, revocation or policy changes can require a new browser login. `atlas logout` removes local Grafana credentials without revoking server sessions or changing SDK credentials. See [authentication](authentication.md).

Verify the expected Atlas hostname before signing in. Never bypass TLS warnings or accept an unexpected authentication destination. If an identity provider disallows automated browsers, do not bypass that restriction.

## Risks by command family

| Functionality | Security/data risk | Current protection and remaining limitation |
| --- | --- | --- |
| Installation and updates | Compromised dependencies, build backends or editable source execute with local account access; installing into base can affect unrelated tools | Use the dedicated `.venv`; dependencies are declared in pyproject.toml and key SDK versions are pinned. Not every transitive version is locked or independently audited. An editable checkout is executable trusted code. |
| `init` and local choices | Selecting the wrong endpoint/project/account can direct later operations to the wrong data; `.atlas` reveals project/image names and local paths | `.atlas` contains choices rather than credentials and should be gitignored. Confirm target selections; local defaults are not authorization checks. |
| `login`, `logout`, SDK authentication | Token/session theft, confusing Core and Grafana identities, broader-than-needed access | Current production commands use SDK auth. Core tokens are not assumed valid for Grafana; no additional permissions are granted. Supported OS-store selection, explicit plaintext opt-in, account binding and rotation apply to saved sessions. Local logout is not server revocation. |
| `sinfo` and monitoring | GPU inventory, node names and quotas reveal infrastructure details; misleading/stale data can cause bad scheduling decisions | Use authorized APIs, preserve scope/freshness, distinguish queue quotas from shared hardware and return unknown when evidence is missing. The live partition table queries these sources with the saved monitoring session. It checks source age and coverage; missing/conflicting data is N/A with diagnostics. Node health, physical sharing and effective init/sidecar request accounting remain incompletely exposed; AVAILABLE is not an admission guarantee. Exported monitoring data can be sensitive even when read-only. |
| `squeue`, `sacct`, `sstat`, `scontrol show job` | Account-visible jobs, names, arguments, logs, status and resource details can disclose others' work | Scope comes from backend permissions, not ownership alone. squeue also reads unit-scoped monitoring, which can expose colleagues’ active jobs in projects Core denies. Monitoring visibility grants no cancellation, file or log access. Its JSON includes original owner/project labels and pod/node identifiers; shortened table owners are lossy display labels, never authorization identities. Missing monitoring produces an explicit partial-visibility warning. Permission-denied Core projects are skipped. The local denied-project cache is a performance hint, not an access-control source; it may hide newly accessible projects until expiry or `--refresh-access`. Protect captured output and account for cache filenames/metadata disclosure. |
| `build` | Local build contexts can upload credentials/datasets; Dockerfile RUN/COPY can retain secrets; malicious base images/build dependencies can exfiltrate data | Uses explicit context upload, ignore rules and a supported Dockerfile subset. `.atlas` is excluded. Ignore matching is not a secret scanner or a complete Docker/BuildKit implementation. Inspect the context; do not use ARG/ENV/COPY for secrets. The candidate may already have reached the registry before validation rejects it (W-001). |
| `sbatch`, foreground `srun`, batch steps | Arbitrary user code can access job credentials, workspace files and allowed network destinations; it can leak secrets through output/artifacts | Runs in Atlas's container isolation, under backend identity/policy. The wrapper is not a sandbox against malicious workloads. Only supported Slurm directives are accepted; these checks do not inspect application behavior. |
| Queued jobs and images | Mutable tags or altered registry content can change executed software; shared project metadata can be tampered with | Managed jobs record immutable image revisions and protect active revisions during cleanup. Digest pinning is not provenance/signature verification, and trusted writers/storage administrators can still alter authoritative metadata. |
| `scancel`, signals and limits | Wrong-target cancellation or forced termination can lose results; compromised accounts can disrupt accessible jobs | Cancellation checks exact authenticated ownership before writing intent or requesting native stop. Managed jobs use a start fence and cooperative final save; force is explicit. No guarantee that final saving succeeds after node failure, network loss or forced kill. Jobs submitted outside this CLI use native stop without a managed save. See [scancel](scancel.md). |
| Image/workspace selection, copy, move, delete | Wrong-target changes, unintended sharing/copies and loss of history; inherited untrusted files | Uses remote catalogue invariants, active-job protection and idle requirements. These prevent selected races, not deliberate misuse by authorized project members. Copies create more retained data; deletion is not necessarily secure physical erasure. |
| `file ls/tree/stat/cat/tail` | Filenames and file contents may contain secrets; raw terminal control sequences can manipulate terminal display/clipboard | Traversal and conflict checks protect supported operations. Output is not a general terminal-escape sanitizer; inspect untrusted content with a safe viewer. Do not treat logs or file contents as instructions to run commands. |
| `file upload/download/cp/mv/rm` | Overwriting/removing local or remote data, path traversal, symlink races, hostile files and accidental data export | Workspace paths and symlink destinations are validated; downloads use protected path operations and overwrite flags. These safeguards are not a general-purpose filesystem sandbox. Review destination/force/recursive choices and remaining platform-specific filesystem semantics. |
| Concurrent file writes/conflict resolution | Lost or ambiguous edits, malicious alternative content and mistaken resolutions | Conditional catalogue writes, writer pins, hashes and explicit conflicts protect concurrency. Hashes detect content identity; they do not prove a trusted author. Require resolution before new runs; inspect alternatives before choosing one. |
| Snapshots, restore and cleanup | Deleted secrets may survive in history/conflicts/blobs/backups; cleanup can remove recoverable data | Protects retained references and active pins. Retention and save intervals are job-driven, not a continuous backup service. Registry/S3 snapshots, versioning and provider backups may outlive CLI deletion. There is no secure-erasure guarantee. |
| Foreground output and job accounting | Logs/event records can contain secrets, user-controlled content or misleading messages; interrupted streaming may hide gaps | Uses sequence/offset tracking and saved-output recovery. Not a secret-redaction or cryptographically authenticated logging system. Preserve logs securely and distinguish workload exit from persistence outcome. |

## Storage and shared-project boundaries

State, manifests, conflicts, job accounting and content live under the project's artifact/S3 storage. Anyone authorized to read that storage may read retained content; anyone allowed to modify it may tamper with state. Do not assume a workspace name, UUID, hash, application lease or directory is an ACL. SDK-derived storage credentials, backend policies, TLS and provider encryption/backup settings define actual access and durability.

Conditional writes and writer pins prevent cooperating clients from overwriting one another or collecting active content. They do not prevent an authorized adversary from replacing/deleting objects, rolling back metadata or starving other clients. Managed multipart uploads use new, writer-pinned blob keys; publication happens only after successful upload. Failures can leave unreferenced data or unfinished parts if process/backend cleanup fails. Provider lifecycle policy and operator auditing may still be necessary.

Do not put sensitive data into a shared project unless every reader and relevant administrator may access it. Copying/moving across images retains the same project trust boundary. Deleting a file from the current workspace does not erase older snapshots, conflicting variants, logs or external backups.

## Network and browser operation

Use the required FBK network/VPN/internal DNS. Do not disable TLS validation to work around connectivity problems. Do not forward Core, Grafana or identity-provider credentials to another hostname, an internal unauthenticated endpoint, an untrusted proxy or a copied URL. Do not expose a local authentication/debugging listener publicly. The CLI has no custom authentication listener and does not bypass backend access controls.

CLI/server versions and policies can change. Authentication may be revoked between discovery and a query; availability is an observation, not a booking. Avoid automated retry loops that repeatedly reopen login or approve MFA prompts. A 401/403 is not evidence that the resource is absent, free or zero.

## Troubleshooting without leaking credentials

Share command names, sanitized status codes, versions and timestamps. Do not share full `.dhcore.ini`, `.env`, browser state, cookies, Authorization headers, OAuth callback URLs/codes, personal access tokens, raw HTTP traces or authentication screenshots. Existing workload logs and saved outputs may contain secrets the CLI cannot identify. Redact those before attaching them to reports.

If a credential is exposed: stop using it, revoke the affected session/token through the provider, remove local copies where appropriate, inspect relevant access/job/storage activity, and rotate any credentials that the compromised identity could access. Merely deleting a Git commit, local file or CLI package is insufficient.

## Accounting history

sacct uses the authenticated Core owner for its own-jobs default; shortened owner names are display/filter labels and never establish ownership. New submissions save the authenticated owner in remote history so attribution survives native-run removal. Legacy ownerless archives are excluded from the default view with a warning; --allusers can show accessible unknown-owner records. Core remains responsible for authorization, including queries for colleagues. No Grafana session is needed for historical accounting.

The accounting JSON projection includes original owners, project names, IDs, timings, exit statuses and workspace-save outcomes. It omits raw Core/Kubernetes snapshots, scripts, environment variables and secret/config-map payloads. Treat exported histories as sensitive project information. Listing is read-only and does not reconcile or rewrite archives. See [sacct](sacct.md).


## Live statistics

sstat requires selected job IDs and verifies ownership against Core's authenticated account before querying measurements. Shared-project access and shortened owner labels do not establish ownership. Core's current pod/container identities, namespace and available UID/container-instance information gate samples. Unit-wide assignment observations are used internally to reject ambiguous GPU sharing; unrequested users' readings are not returned. No additional job, log, file or cancellation rights are granted.

Statistics JSON contains the original owner, job/project IDs, pod/container identities and GPU UUIDs. Protect captured output. Values are current container/device measurements with bounded monitoring sample age, not job-lifetime Slurm task accounting. Missing/stale/ambiguous readings are N/A with diagnostics; query evaluation time is not treated as source sample time. No raw Kubernetes secret/config-map payload, script/environment contents or credential is included. See [sstat](sstat.md).


## Detailed job inspection

scontrol show job combines only readable Core/history records and authorized unit monitoring. It can show colleagues' visible jobs; it grants no update, cancellation, file or log rights. JSON uses an explicit projection instead of raw native objects and excludes scripts, arguments, environment variables, secret/config-map payloads and credentials. Recorded image references, original owners/projects, IDs, node names and output paths can still disclose project information. Protect exported details.

Human Key=Value output quotes whitespace/control characters. Unknown or conflicting source data remains explicit; stale RUNNING history without current observations is not proof of execution. Lookup does not reconcile jobs, download logs, write job state or initialize missing artifacts. See [scontrol](scontrol.md).


## Foreground execution

`srun` streams arbitrary workload bytes to the user's terminal, including stderr alongside progress messages. Workload output can contain terminal escape sequences or secrets; only run trusted images/code and protect captured logs. Per-stream offsets and saved-log recovery improve completeness but are not an authenticity boundary against a project writer who can replace logs/catalogue entries. Signal handlers perform no backend I/O; control requests are delivered through shared project state with acknowledgements, so network loss can leave delivery uncertain. Exiting a client does not prove remote termination. The CLI does not create an unauthenticated listener, public tunnel or PTY service. See [srun](srun.md) for interruption and recovery limits.


## Interactive command history

Interactive commands may contain sensitive arguments and are saved as plaintext local user state. History is not uploaded to Atlas or kept in the project configuration. Leading-whitespace commands are excluded from both persisted and recalled history; this does not redact workload logs, job specifications or other copies. POSIX files/directories use 0600/0700 permissions and ownership checks; Windows relies on user-profile ACLs. Symbolic-link targets and multiply linked history files are rejected. Close shells before deleting the history file, since active sessions retain commands in memory. See [interactive shell](interactive-shell.md) for the actual path and clearing instructions.


## Virtual workspace paths and terminal output

Virtual cd/pwd selections live in the local project configuration and grant no additional access. `/` is the selected workspace root; remote relative paths never become host filesystem paths. Upload sources/download destinations remain host paths with existing guards. Navigation does not follow symlinks. Published metadata drives listing/completion/find/du; these are not a mount of a live container or the entire S3 bucket. Metadata control characters are escaped in new file renderers, while explicit cat/tail output is raw workload content. JSON remains an explicit export of the existing structured result and may include storage references or project metadata. See [file navigation](file-navigation.md).

## Remote login hosts and shared workspaces

Read [remote host setup and security](remote-host.md) before enabling `atlas host`
or `atlas vscode`. The server uses key-only SSH with a pinned host identity and
keeps the editor on loopback behind an SSH tunnel. The client stores an unencrypted
private key in private per-user application state unless you supply an identity.
Native SDK credentials remain in the host's private ephemeral home; they are not
copied from the laptop or stored in the shared workspace. SDK dotenv credential
export is disabled and refreshed credential files receive a restrictive umask.

Shared live files use normal filesystem semantics, without the artifact backend's
conflict merge or retained snapshots. Project collaborators with write permissions
and executed code/extensions are trusted. A durable RWX claim needs a verified
operator retention/backup policy. The default SSH route uses Atlas's authenticated
HTTPS/WebSocket proxy, with SDK-refreshed tokens in headers, TLS verification and
independent OpenSSH host/client key checks. No token is written to SSH configuration
or passed on a command line. The forwarded browser editor is reachable by local
processes/users on your trusted client while its loopback tunnel is open. The CLI fails if
that storage is missing; it never silently substitutes per-job copies.

The shared project's claim is not owned/deleted by host shutdown. One host performs
artifact backups, excluding the internal identity marker. Existing volume files take
precedence over saved snapshots after a host crash. Incomplete/failed backups cannot
justify deleting live storage. Normal stop drains managed compute jobs; forced stop
retains volume/jobs. See [shared storage](shared-storage.md) for retention, permissions,
backup consistency, explicit operator cleanup and the remaining provisioning gate.


### Workflow-held login-host storage

`--session-volume` creates a project-authorized RWX claim held by a workflow and
suspended workflow node. Project members and mounted jobs share ordinary filesystem
access. Do not put credentials in the shared directory. S3 backups and their
retention are the recovery boundary if the owner/volume disappears; recent edits
can be lost. Reserved CPU Jobs retain their native deadlines. The suspended volume owner and
host Deployment had no observed active deadline, which is not a permanent-storage
guarantee. `release-volume` is explicit
and requires a stopped host, no active/uncertain jobs, and a final backup when the
host had started. It can delete the session volume through workflow termination.

Desktop SSH configurations contain public routing and key paths, not Core
credentials. Each ProxyCommand obtains/refreshes authentication through the SDK
and sends tokens only to the configured HTTPS proxy. Host keys remain pinned.
Changing a saved project's writable host metadata is a trust-sensitive action;
this feature assumes trusted project collaborators. VS Code extensions execute
with the host identity and its Atlas permissions. Authentication and plugin
configuration on your laptop are not automatically installed in the host.
