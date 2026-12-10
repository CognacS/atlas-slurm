# Redundancy and simplification audit — 2026-12-10

Implementation status — 2026-12-10: the confirmed simplifications below are now
implemented and locally tested. Existing-host SSH/transfer checks passed. The new
CUDA recipe passed CPU startup/shared-environment checks and a replacement-volume
recovery cycle; see [live-verification.md](live-verification.md). Dated discussion entries below record
prior decisions; [remote-host.md](remote-host.md) is the current usage guide.

Scope: current command structure, file paths, authentication, connection setup,
source packaging, image preparation and first-use workflow. Findings are based
on local source inspection. This is a review/proposal, not implementation
approval. Runtime ZIP nondeterminism was reproduced locally; no live jobs or
credentials were used for this audit. Installer remains the top backlog priority.

## Native host output requirement

The user requires ordinary commands such as ls to execute on the host and return
that command's actual output, rather than a local formatter's approximation.
The same mechanism should support other ordinary commands. Preserve stdout,
stderr, exit status, stdin and the chosen terminal context. A stateful remote
shell is needed for cd, environment activation, pipes, redirections and aliases.
Existing atlas host connect already opens native SSH and should be reused.
Exact formatting depends on the same cwd, environment, locale and TTY context;
these must not be silently changed by a local rendering layer.

Current local atlas file ls / REPL ls already selects an owned READY host when
possible, but runs volume_files' Python handler and uses S3 for responses. It
does not execute /bin/ls. Its guarded structured API and historical artifact
browsing can remain explicit capabilities separate from native shell execution.

## Findings

| ID | Area | Current behavior | Simplification | Assessment |
| --- | --- | --- | --- | --- |
| R01 | Ordinary terminal commands | Local ls/cat/find/du currently reproduce selected terminal behavior through a Python file API. | Run actual host commands and forward stdout/stderr and exit status unchanged. Reuse an SSH shell for cd, activation, pipes and redirections; keep artifact browsing explicit. | New user requirement; existing host connect already provides a native shell. |
| R02 | Local listing transport | Even healthy-host file ls ships runtime code, coordinates catalogue activity and returns its result through S3. | For native browsing, use the SSH output directly. Keep guarded metadata RPC only where a structured file API is needed. | Confirmed overhead; host reuse is already implemented. |
| R03 | Reading and following files | cat/tail stage whole files and transfer through artifacts; tail -f only follows managed job outputs. | Use native cat/tail over SSH for host commands; keep a distinct job-log view for Core log streams. | Confirmed overhead and functional difference. |
| R04 | Upload/download | A ready host still transfers content through temporary local/remote staging, S3 blobs and manifests. | Use the established SSH transport for live host transfers, retaining verified staging/no-clobber semantics and artifact-only fallback. | Confirmed overhead; direct transfer must preserve write safety. |
| R05 | Remote moves | mv may copy/stage/install/delete an entire tree instead of renaming it. | Use native host mv in shell mode. For the guarded API, use an equivalent descriptor-based rename only when overwrite/race semantics are preserved. | Confirmed; guarded-API optimization is conditional. |
| R06 | Directory state/completion | Even virtual pwd can make a full remote request; local completion reads saved manifests while ls sees live files. | Use persistent remote shell cwd and native completion for terminal commands; keep artifact navigation separate. | Confirmed inconsistent sources and avoidable work. |
| R07 | Host/helper/artifact backends | The same live handler already serves a ready host or temporary helper; artifact operations have a separate backend. | Reuse the host when available, retaining a clear host-free fallback. Share transport contracts and helpers without pretending saved artifacts are live storage. | Existing reuse; distinct backends are necessary. |
| R08 | host versus vscode | Both expose the same full lifecycle command tree; vscode currently selects the browser editor rather than desktop Remote SSH. | Use one host lifecycle with explicit SSH/desktop/browser connection modes. Preserve old forms as aliases. | Confirmed command duplication and misleading naming. |
| R09 | Action-specific flags | Host list/status/stop accept start-only image/claim/build/resource flags. | Give each action relevant options through shared parser helpers. | Confirmed confusing/irrelevant option combinations. |
| R10 | Connection setup/export | CPU-host, per-job and latest-job SSH registration are separate paths; managed Include writing is duplicated. | One target-preparation/SSH installer shared by host and job operations, with target-specific ownership/key validation. | Confirmed duplication; connection_files already provides useful reuse. |
| R11 | One-time SSH setup | host start registers the CPU alias but not the fixed latest-job alias. | Register both locally during host startup; retain explicit export as an advanced repair operation. | Confirmed extra user step; laptop registration cannot be performed by a remote-host-only invocation. |
| R12 | Status and diagnostics | status, host status and host doctor overlap, but provide different health/lifecycle/backup detail; doctor is mostly static and requires initialized state. | One health/inventory backend; concise overview, detailed host view and usable preflight before login/init. | Confirmed overlap; views should remain distinct. |
| R13 | Backups/checkpoints/recovery | host backup, file snapshots configuration/history/cleanup and planned host recover split one persistence domain. | One workspace persistence service and consistent help grouping. Preserve agreed public entry points as delegates. | Confirmed grouping issue; recovery design is confirmed but not implemented. |
| R14 | Image and project selection | Image/workspace info/show/shorthand forms overlap; build selects its result; init can reset image/workspace choices. | Document canonical verbs and automatic selection. Keep Docker-like build; preserve existing project choices on ordinary reuse. | Confirmed aliases and avoidable repeated setup. |
| R15 | Installation/onboarding | Python environment, monitoring extras, browser binaries, PATH and SDK prerequisites are separate manual steps. | The already prioritized installer should prepare software and reuse existing SDK configuration; ask only for missing account setup. | Confirmed workflow gap; native Windows SSH remains unsupported. |
| R16 | Login verification | One login repeats Core identity, host discovery, monitoring identity, datasource/capability checks and post-install verification. | Reuse one bounded verified context/result during the invocation, refreshing after authentication/account changes. | Confirmed repeated work; independent service credentials remain necessary. |
| R17 | Host monitoring login | Status/token-list/install/status can use separate SSH/RPC sessions; a host created after first login lacks its own Grafana session. | Batch host login into one acknowledged operation; incorporate missing host monitoring setup into the normal onboarding flow. | Confirmed overhead/gap; browser interaction may still be required by the identity provider. |
| R18 | Latest and short job IDs | @last and prefix resolution can list and fetch all archived jobs sequentially. | Maintain compact latest-submission and UID/native-UID indexes, with migration fallback and full ambiguity checks. | Confirmed cost; retain latest-own-submission semantics. |
| R19 | SSH connection validation | Identity and owned-job/host records are reread through several layers; acknowledged-key reuse is already partly optimized. | Reuse a request-scoped identity/snapshot; repeat mutable checks only at authorization, acknowledgment and final endpoint/expiry boundaries. | Confirmed repetition; do not remove required security checks. |
| R20 | Jump-service startup | Every connection packages source, opens SSH to launch a singleton, then opens another session to verify admission. | Install/run with host lifecycle; check and reuse a healthy monitor, repairing only when needed. Batch startup/admission acknowledgment. | Confirmed repeated work; preserve destination verification and stale-route removal. |
| R21 | Runtime archive identity | Identical runtime source produces different ZIP bytes because member timestamps change; the jump cache hashes those ZIP bytes. | Use deterministic member order/timestamps/content and a stable digest. Reuse the fixed-ZipInfo precedent in host_login. | Confirmed locally reproduced defect; no source mutation needed to reproduce. |
| R22 | RPC source deployment | File, monitoring and interactive-control paths have separate source packaging/bootstrap conventions and may ship code per operation. | One versioned host-side control package with small fixed RPC payloads; keep distinct required runtime/full-package contents. | Confirmed repeated packaging; never ship user code or caller credentials implicitly. |
| R23 | Image-cache invalidation | Host-image fingerprint includes all CLI source/templates, so unrelated UI changes can trigger environment rebuilds. | Separate environment-image identity from control/runtime software version and reuse private code updates. | Confirmed cache coupling; preserve immutable image pins and protocol compatibility. |
| R24 | GPU environment setup | Requesting a GPU does not provide PyTorch/CUDA; image, host and shared environment choices can require repeated explanation/setup. | Show the selected compute environment and provide a verified GPU recipe; reuse existing shared-environment inheritance. | Workflow simplification, not a removable host/compute distinction. |
| R25 | Latest-job connection semantics | A new batch/foreground submission becomes @last and makes the fixed latest-job SSH entry reject it. | Make the selected target visible and discuss a separate latest-interactive/pinned connection target without changing @last silently. | Confirmed usability edge case; current semantics are deliberate. |
| R26 | Editor configuration layers | Launcher, editor-only SSH view and terminal dynamic SSH config look duplicative but address distinct parser/connection behavior. | One automatic setup service should own them. Hide implementation layers from ordinary usage; retain offline configuration parsing. | Necessary layers following verified VS Code failures; do not collapse blindly. |
| R27 | Documentation/templates | README/backlog contain stale no-PTY/deferred-debugging statements; packaged templates duplicate examples. | One current feature inventory and canonical guide/reference; one template source with generated examples or release equality checks. | Confirmed drift and maintenance duplication. |
| R28 | Command registries/options | Remote allowlists, parser/help lists and common arguments are maintained separately. | One capability registry and shared option definitions; keep Slurm command names and useful terminal aliases. | Confirmed maintainability duplication; aliases themselves are useful. |

## Boundaries to retain

- Core SDK credentials and Grafana sessions authorize different services.
  Local and host rotating Grafana sessions must not be replaced by copying one
  cookie between independent clients. One login UX can still reuse/batch checks.
- Slurm commands have distinct semantics; retain sbatch, srun, salloc, squeue,
  sacct, sstat, sinfo, scontrol and scancel while sharing backend work.
- host stop, storage release, scancel, image cleanup and snapshot cleanup destroy
  different things. Group their safety machinery, not their meaning.
- The login host remains optional. Native host execution needs a reachable host;
  artifact inspection and host-free file access remain explicitly different routes.
- Local choices, remote catalogue and private runtime credentials have different
  responsibilities. Eliminate repeated work, not the separation of concerns.

## Proposed functional grouping

Session/setup (login, init, status); environments (build/image); Slurm resources
and jobs; host lifecycle/connections; workspace/files; backups/checkpoints/recovery;
advanced storage/diagnostics. Use help grouping and aliases before renaming agreed
commands. Ordinary host shell commands should not need individual reimplementations.

## Evidence map

- Native/live files and fallback: src/slurm_atlas/storage/live_files.py (host_for, launch,
  operation, run), volume_files.py (metadata, operate), file_commands.py,
  file_exploration.py, shell_completion.py; tests/test_live_files.py.
- Commands and modes: cli.py parser/dispatch; remote_sessions.py host_command;
  status.py; lifecycle.py; config.py; storage_commands.py.
- Authentication: auth.py login_command/account_scope; host_login.py remote_call/login;
  host_monitoring.py Agent; monitoring.py verify/monitoring_session; core.py.
- Connection/runtime costs: interactive.py connect/authorize; interactive_jump.py
  ensure_jump; interactive_host.py operation; last_ssh.py; editor_settings.py;
  editor_ssh.py; service.py jobs; job_ids.py last_submitted/service_id.
- Stable versus unstable bundles: bundle.py runtime_archive uses current ZIP member
  timestamps; host_login.py remote_call uses fixed ZipInfo timestamps.
- Environment/image coupling: host_environment.py inputs/prepare;
  workload_environment.py; templates/Dockerfile.*; examples/*; README.md;
  docs/feature-backlog.md.


## User decisions and review order — 2026-12-10

These are accepted directions for review, not application changes implemented by
this document update. The user asked to explain unclear rows and then review
accepted points individually.

| Order | Rows | Accepted direction |
| --- | --- | --- |
| 1 | R01/R02/R03/R05/R06 | Prefer a native SSH terminal through atlas host connect. atlas host start starts/reuses the host; it does not enter the terminal. Retain all file commands but deprecate them. Do not separately optimize/reimplement ordinary terminal commands as the primary workflow. |
| 2 | R07 | Retain distinct live/artifact fallback responsibilities and reuse common internals where appropriate; deprecation does not mean deleting existing file capabilities. |
| 3 | R08 | Editor-independent CLI. No new VS Code-specific commands; users choose their editor using ordinary SSH targets. Review the existing vscode namespace, browser-editor defaults and editor-preference automation for compatibility/migration rather than silently removing them. |
| 4 | R09 | Action-specific arguments/help and shared option definitions. |
| 5 | R10/R25 | One connection-target/SSH registration service. Support @last for latest own submitted job and @lastint for latest own interactive submission in the selected project. The @lastint feature is not implemented yet; detailed inactive-job and alias behavior will be reviewed. |
| 6 | R12 | Shared status/diagnostic backend; explain and settle overview versus host detail versus active diagnostics before implementation. |
| 7 | R13 | One workspace persistence domain/service, retaining the agreed recovery contract and public convenience entry points. |
| 8 | R14 | Canonical command verbs and preservation/reuse of existing image/project/workspace selections; retain Docker-like build. |
| 9 | R15 | Installation handled by the top-priority installer. |
| 10 | R16 | Reuse login identity/verification results within one operation, preserving service/session security boundaries. |
| 11 | R19 | Reuse connection-scoped state, retaining fresh authorization/expiry/endpoint checks where required. |
| 12 | R20 | Reuse the host's jump monitor; initialize with lifecycle and repair only as necessary. |
| 13 | R24 | Include compatible CUDA userspace support in the common host/compute base image. ML frameworks and other workload packages are user-managed. Validate deployed driver/GPU compatibility; distinguish shared environments from private container modifications. Exact runtime/toolkit contents still need review. |
| 14 | R28 | Shared command capability registry and parser definitions. |

Functional grouping accepted: session/setup; environments; Slurm resources/jobs;
host lifecycle/connections; workspaces/files; backups/checkpoints/recovery;
advanced storage/diagnostics.

Still awaiting informed approval after explanation: R04 transfer UX, R11 automatic
initial target registration, R17 host monitoring login, R18 reference indexes,
R21 deterministic runtime ZIPs, R22 cached host RPC code, R23 image/cache separation,
and R26 editor configuration layers. R27 documentation/template consolidation is
explicitly postponed. Do not treat questions or requests for explanation as approval.


## Further user decisions — 2026-12-10

- R04: expose atlas host upload LOCAL REMOTE and atlas host download REMOTE LOCAL.
  Initially delegate to the existing file upload/download implementation; retain
  the old file entry points as deprecated compatibility paths. SCP-like usability
  does not imply the existing transfer engine is already native SCP or has its
  performance/overwrite behavior. Exact path/default semantics will be reviewed.
- R08/R26: editor-independent SSH integration is accepted. Make managed targets
  easy to discover through the user's SSH config for VS Code or other SSH-capable
  IDEs. Do not introduce the previously proposed VS Code-specific connect commands.
  Existing editor-specific helpers need a safe migration, not unreviewed deletion.
- R11: automatically register CPU-host and latest-interactive connection targets
  during local host setup, removing separate routine SSH-registration steps.
- R17: simplify/batch local/host monitoring login and integrate missing host login
  into the normal flow, retaining independent service/client authentication.
- R18: compact per-account latest-submission/latest-interactive and ID indexes
  are accepted, preserving ownership, scope and ambiguity checks.
- R12: the shared status/diagnostic direction remains accepted, but the user asks
  for a more detailed division of responsibilities before settling its UX.
- R21, R22 and R23 still require clearer explanations and approval. Explain that
  runtime packages contain this CLI's execution/control code, not user Python
  environments or application libraries; code transfer and image rebuilds are
  distinct mechanisms.
- R24: match the CUDA userspace version used by the relevant Atlas Coder image
  for continuity. The exact deployed Coder image/version has not yet been verified.
  Do not substitute the driver's advertised maximum CUDA capability for an image
  toolkit/runtime version. ML frameworks remain user-installed. Explain which
  filesystem locations are shared versus private to one running container.


## Further approvals and filesystem question — 2026-12-10

The user approved the proposed R08/R11/R26 editor-independent SSH integration,
R12 overview/detail/diagnostic division, R21 deterministic runtime archives,
R22 cached host control code with small requests, and R23 separating ordinary
CLI updates from environment-image rebuilds. These remain unimplemented plans.

Transfers: the host upload/download names are accepted, and recursive -r support
is required. The user asks whether to keep the current artifact-backed transport
or use direct SCP/SSH for performance. No head-to-head transfer benchmark has
been run. Direct SSH avoids current staging/S3/control overhead, but selecting
that backend is a recommendation pending agreement; retain required transfer
safety semantics if changed.

The user asks whether all changes in the running host can be stored on the shared
volume, inherited by jobs and backed up without per-job copying. Current sharing
covers mounted workspace paths, not the whole root filesystem. Shared HOME,
user package/install prefixes and environments are a candidate practical scope;
full writable-root sharing is a materially different, unverified design and
must not be promised or implemented from the question alone. In particular,
concurrent reuse of an OverlayFS upper/work layer is unsupported by Linux.
Clarify the required scope before settling this part of the plan.


## Transfer and persistence scope confirmed — 2026-12-10

- Retain atlas host upload LOCAL REMOTE and atlas host download REMOTE LOCAL,
  with recursive -r support. The user approved using the fastest available method
  under this interface rather than requiring the old artifact-backed engine.
  Select a tested suitable transport without changing transfer semantics; direct
  SSH avoids the existing artifact relay when a host is available. Performance
  policy/benchmarks remain implementation work; do not promise one universally
  fastest protocol or benchmark every invocation. Preserve staging/overwrite and
  uncertain-write safeguards; do not replay an uncertain mutation via another route.
- Common image contains the OS, Coder-aligned CUDA userspace and essential Atlas
  tooling. User-managed environments, library/tool installations, repositories,
  datasets and outputs should be directed into shared storage automatically,
  visible to jobs and covered by artifact backups without per-job file copying.
- Full live root-filesystem propagation is not required. OS-level changes, such
  as system package installation and /etc edits, belong in the Dockerfile/image.
  Private runtime credentials/service state remain outside the shared user area.

The user confirmed that host upload/download require a running usable host.
If unavailable, report the condition and instruct atlas host start; do not silently
start a helper or provision resources. The login host remains optional for the
overall CLI and existing deprecated file operations retain their compatibility/
fallback behavior. Transfer-interface review is settled; implementation is pending.


## Connection review settled — 2026-12-10

- Stop bundling browser-based code-server in the default host image and deprecate
  its editor-specific CLI entry points. SSH is the standard connection mechanism;
  users choose any compatible desktop IDE or install additional tooling themselves.
  This does not remove desktop Remote SSH support or the SSH server.
- @lastint identifies the latest owned interactive submission in the selected
  project, even after it ends. Do not silently fall back to an older running
  allocation. Report the selected allocation's terminal/unavailable state clearly.
- Local startup registers the stable CPU-host target atlas-PROJECT and the
  latest-interactive target atlas-PROJECT-lastint. Existing target migration must
  preserve agreed reference semantics and avoid silently repurposing old aliases.

These are confirmed design changes; the currently installed program has not yet
been modified to implement them.


## Authentication/degradation policy settled — 2026-12-10

- If Core-backed host startup succeeds but Grafana authentication fails, is
  unavailable or requires further sign-in, keep the host usable. Report that the
  host is ready and monitoring is not connected; preserve SSH, submission and
  storage functionality. atlas login completes only missing authentication.
- Noninteractive commands never initiate browser login or wait for user input.
  They reuse existing credentials; report an error or explicit reduced monitoring
  according to the command's supported contract. Unknown metrics are not zero.
- Keep per-operation identity/verification reuse and local/host RPC batching,
  without merging Core and Grafana credentials or sharing a rotating cookie
  between independent clients. Required fresh authorization checks remain.


## Control updates and image replacement settled — 2026-12-10

- After a laptop CLI update, the next host interaction may automatically refresh
  compatible Atlas control code without rebuilding the environment image or
  restarting workloads. Existing jobs retain their original runtime; new commands
  use the refreshed control code.
- Rebuilding an OS/CUDA environment does not alter running hosts/jobs. Retain their
  pinned image until explicit host replacement; show that a newer revision exists.
  Shared user files/environments survive replacement through the existing volume.
- Control-code refresh and later image builds are complementary: an image contains
  a baseline CLI; private versioned control updates cover compatible changes
  between image builds. A new image can incorporate the released CLI baseline.
  This does not authorize scheduled image builds or automatic host replacement.
- Compatibility must include required Python/SDK/system dependencies. Changes that
  need a new environment cannot be treated as a source-only control refresh. Use
  coherent versioned code selection, not a mixture of files from several releases.


## Repeat initialization approved — 2026-12-10

The user approved non-destructive repeated atlas init: show/preserve the existing
project, image and workspace rather than resetting them. An explicitly different
project argument requests a switch. Backup command grouping and transfer overwrite
policy are still being clarified; do not treat them as accepted yet.


## Backup interface and overwrite policy settled — 2026-12-10

- The user approved atlas backup status/save/list/configure/cleanup as the canonical
  backup group, with atlas host backup as a compatibility alias for backup save.
  Metadata/status/configuration/history/cleanup work without a running host;
  saving the live workspace requires one. atlas host recover retains the agreed
  explicit checkpoint-selection and automatic verified recovery behavior.
- backup save waits for the save outcome by default, showing progress and clearly
  reporting completeness/partial failure. The proposed --no-wait option returns
  after requesting the save, without implying it has completed.
- New host upload/download do not overwrite existing destinations unless --force
  is supplied. Preserve this consistently across selected transports; do not
  inherit SCP's silent overwrite default or add mandatory confirmation prompts.

Next user-visible detail: how to make ordinary Python installs land in shared
storage automatically (a default shared Python environment versus requiring
manual activation), while preserving alternate user-managed environments.


## Shared default Python environment approved — 2026-12-10

New workspaces automatically receive a shared default Python environment. Host
terminals activate it, and jobs use it by default, so ordinary pip installs are
persistent and visible to subsequent jobs. Preserve existing workspaces and
explicitly selected user-managed venv/Conda environments. Atlas's internal Python
runtime/dependencies remain isolated from user packages. Compatibility checks
must prevent silent use of an environment with an incompatible replacement image.


## Consolidated review outcome

User-facing decisions from this review are settled. Implementation has not begun.
The installer remains the first priority, with its platform/distribution design
still to be completed separately. The agreed simplification scope is:

1. SSH-first host terminal; deprecated file commands retain compatibility.
2. Host upload/download with -r, explicit --force and a suitable fast transport;
   a running host is required and no temporary helper is silently started.
3. Editor-independent SSH targets, automatic local registration, no bundled
   code-server, and @last/@lastint with explicit latest-submission semantics.
4. Common Coder-aligned CUDA base and persistent user installations/default Python
   environment, with user overrides and private Atlas runtime isolation.
5. Shared status/auth/diagnostic services, non-destructive repeated init, clear
   command groups and registry, and monitoring degradation without blocking jobs.
6. Deterministic/cached control code, compact job-reference indexes and reused
   connection/jump service state, retaining required current authorization checks.
7. Compatible control updates without running-job interruption; environment image
   adoption remains explicit. New images provide a baseline CLI installation.
8. The separately confirmed backup/checkpoint/log/recovery contract, including
   explicit checkpoint selection and original-image retention.

Verification work remains: inspect actual Coder CUDA image/version; benchmark
transfer backends without asserting a universal fastest protocol; design/test
editor-independent dynamic SSH targeting; cover Windows/WSL limitations during
installer design. These are engineering checks, not reasons to repeat settled
user decisions. Documentation/template consolidation remains explicitly deferred.
