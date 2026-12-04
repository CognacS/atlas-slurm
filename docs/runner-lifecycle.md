# Atlas runner lifecycle

The runner validates requests, restores saved workspace state, executes the workload and publishes file changes. Routine queued/running work does not prompt for input. Unresolved workspace conflicts require explicit resolution. Temporary upload failures do not by themselves terminate user code; deadlines and final-save budgets still apply.

The diagram and ordered restore/save steps below describe the default artifact backend.
For the optional shared backend, use the shared-host sequence at the end of this page.

## Submission and remote execution

```mermaid
flowchart TD
    A[atlas sbatch or foreground srun] --> B[Resolve project, image and workspace choices]
    B --> C[Validate script, supported options and resource requests]
    C --> D{Known incompatibility or saved conflict?}
    D -->|Yes| E[Explain failure before submission]
    D -->|No| F[Record immutable image and job intent; ensure default workspace]
    F --> G[Submit Atlas container job with runner and script]
    G --> H[Atlas queue and container initialization]
    H --> I[Runner starts; start requested timer if positive]
    I --> J[Initialize runtime, credentials, output and control handling]
    J --> K[Inspect actual native limits when available]
    K --> L{Verified shorter native cap before user code?}
    L -->|Yes| M[Report mismatch; do not run user script]
    L -->|No or unknown| N[Select latest saved workspace and register protected baseline]
    N --> O{Workspace conflicts or cancellation?}
    O -->|Conflicts| P[WORKSPACE_CONFLICT; require resolution and resubmission]
    O -->|Cancelled| Q[Finish cancelled without starting user code]
    O -->|Clear| R[Restore workspace; validate paths and metadata]
    R --> S{Restoration succeeded and execution still permitted?}
    S -->|No| T[Do not execute or publish a partial restore]
    S -->|Yes| U[Run script in workspace with image environment]
    U --> V[Monitor command, timer and control requests; stream logs]
    V -. Background .-> W[Incremental saves and eligible history archival]
    W -. Continue .-> V
    V --> X{Why did execution stop?}
    X -->|Script exit| Y[Record user exit code or signal]
    X -->|Requested timeout| Z[TERM user processes; wait 30 seconds; force remaining processes]
    X -->|Cooperative cancellation| AA[Stop managed user workload]
    Y --> AB[Finish output capture; ensure managed workload has stopped]
    Z --> AB
    AA --> AB
    AB --> AC[COMPLETING: final incremental save and bounded retry]
    AC --> AD[Record script, terminal cause, persistence and conflicts separately]
    AD --> AE[Publish final status; release active references and clean temporary state]
    AE --> AF[Runner exits; foreground client returns outcome]
    V -. Explicit native force, crash or platform deadline .-> AG[Final save may be interrupted; retain last durable state]
    M --> AD
    P --> AD
    Q --> AD
    T --> AD
    AG --> AH[Lazy native-state reconciliation and fenced reference cleanup]
```

Startup failures use the same best-effort outcome-reporting/cleanup path where initialized. They never publish an incompletely restored directory as a valid replacement workspace. Native termination can interrupt any remote phase, not only user execution. Unknown-limit discovery must not become an indefinite startup wait.

## Ordered steps

### Before the remote runner starts

1. **Resolve choices automatically.** Use local `.atlas/` project/image/workspace selections and supported one-shot overrides. Default to `main` and atomically create it when appropriate. Do not silently create a misspelled explicit workspace. No implicit application-source upload occurs.
2. **Validate locally.** Parse supported `#SBATCH` options and command-line overrides. Reject unsupported options, outside-workspace output paths, incompatible known resources, known shorter native caps and known unresolved conflicts. Use defaults of one CPU,4GiB RAM and zero GPUs. Resolve compatible profiles internally; GPU jobs rank verified quota-aware capacity before deterministic preference/ID tie breaks. Monitoring failure falls back without opening a browser, and explicit GPU count/type remains mandatory when supplied.
3. **Record and submit.** Protect the workspace/job identity and immutable image revision before job execution. Send the CLI runner, submitted script and job configuration through the supported Atlas function/container path. Keep credentials out of script/source arguments. Submission failure and ambiguous network acknowledgement need recoverable bookkeeping rather than blind duplicate submission. `sbatch` returns the accepted job ID; `srun` waits through queueing and execution.
4. **Let Atlas allocate and initialize.** Queue waiting and platform/image startup before the wrapper are outside the CLI timer. No laptop-side process is required for subsequent saving or timer enforcement.

### Inside the remote runner

5. **Start runtime accounting immediately.** Record wrapper start time. A positive requested limit starts here, before restoration/setup. Omitted time or zero adds no CLI timer. The platform can independently terminate the job.
6. **Initialize the job helper.** Validate required image dependencies, access runtime-injected credentials/configuration, establish control handling/job metadata and initialize the runner diagnostic channel. Do not open or truncate workspace output files before restoration. Templates supply dependencies; no per-job dependency installation is planned. The user script does not implement these mechanisms.
7. **Inspect known native constraints.** Obtain the actual job specification when available and record limits with their source/time. A verified shorter native cap before user code prevents execution. Unknown native deadline is visible and does not block execution; the requested timer still operates. Do not claim a historical seven-day cap is current or that unknown means unlimited.
8. **Acquire the startup workspace baseline.** Atomically coordinate selection of latest published state with active-job/reference protection and lifecycle gates. Recheck conflicts because the queue may have outlasted the submission check. On conflicts, stop before user code with WORKSPACE_CONFLICT; do not hold GPUs waiting for manual resolution. Check already-pending cancellation before starting workload.
9. **Restore the saved working folder.** Fetch required saved file content, preserving ordinary permissions, modification times and symlink entries without following external targets. Validate restoration containment. Restoration does not supply a custom overlay filesystem or make files outside the workspace persistent. Do not execute user code on failed/partial restoration.
10. **Launch the submitted script.** After restoration and execution admission, validate and open workspace output paths; missing parent directories fail clearly. Start in the configured workspace with the image/runtime environment. Honor supported shell script behavior and ordering, not line-by-line Python translation. Sequential single-task `srun` steps use the existing allocation. Stdin forwarding, PTY, `--chdir` and submission environment export are deferred.
11. **Capture and expose output.** Foreground streams go to the corresponding client outputs. Batch output goes to workspace-contained paths, by default combined `slurm-%j.out`, with fixed truncation at opening. `atlas file tail -f` follows managed live job output; when no job filter is supplied and several sources match, choose the newest generated log. Selection is distinct from resolving saved file conflicts.
12. **Monitor while user code runs.** Timer/control checks and incremental saving operate in the background. Temporary save errors do not terminate training. A normal cancellation request is handled cooperatively without an extra service; an unacknowledged request remains pending rather than automatically forcing native termination. Slurm interrupt/hangup targets remain distinct from network unresponsiveness and require verified signal routing.
13. **Save changes periodically.** Default interval is five minutes, configurable. Compare with the job's previous successfully saved local state, not just its initial image or a newer shared state. Upload changed content only, reuse retained content, record deletions and metadata changes, and skip detected changing files for later retry. Merge against current published state with conditional publication: independent/identical results combine; differing alternatives are retained. Publish safe changes and conflict metadata atomically. Do not roll back other jobs with untouched local files.
14. **Check history eligibility during saves.** Default archive threshold is elapsed24hours, configurable; no idle scheduler runs. If eligible and state differs, retain the committed state once using concurrent-safe bookkeeping. Default visible retention is current plus three older states. Protect live/conflict references even when underlying data outlives the visible queue. Retention work must not jeopardize an already durable save.
15. **Handle workload termination.** Record actual script exit/signal. At a positive CLI timeout, TERM the managed user processes, allow30seconds, then kill remaining processes. For acknowledged cooperative cancellation, TERM managed user processes, allow thirty seconds, then KILL remaining managed processes before final saving. This does not automatically force native Core deletion when the wrapper is unresponsive. Explicit forced cancellation or native platform termination can prevent graceful saving. Graceful cancellation details and process-tree coverage require implementation verification; do not promise control of arbitrary escaped processes.
16. **Perform final persistence.** Finish capture, prevent overlapping local save publication, and attempt a final incremental save after success/failure/graceful cancellation. Expose COMPLETING while finalizing. Failed final saves retry within the agreed configurable ten-minute retry window, constrained by native remaining lifetime/grace. Saving may occupy resources beyond the requested CLI runtime. Do not publish a partial startup restore or treat an unacknowledged upload as durable.
17. **Publish outcomes and finish.** Record terminal cause, user exit code/signal, persistence status, last saved generation and unresolved conflicts separately. Release active references after outcome publication as safely as possible; clean job-local temporary state. Do not remove persistent workspace files, required historical/conflict content or retained image revisions. The runner exits and the client reports the recorded outcome.

## Concurrent operation inside a running job

The main script, stream capture, timer/cancellation monitoring and save worker must coexist. Serialize each job's periodic/final save operations; conditional shared-head publication coordinates different writers. Local terminal disconnection does not become an invented automatic cancellation policy. Remote monitoring/storage errors must remain visible without silently creating multiple competing wrappers or duplicate submissions.

Other jobs and file commands may update saved state. They do not update this job's private restored tree. Conflict creation blocks new execution but does not stop existing workloads. For a conflicted path, track the latest successfully saved alternative per contributing source; there is no every-intermediate-version recovery guarantee.

## Terminal outcomes

| Condition | User-script result | Persistence/workspace result | Overall behavior |
| --- | --- | --- | --- |
| Script succeeds and save succeeds | Actual zero | Durable | Successful completion; foreground zero |
| Script succeeds and alternatives are all saved as conflicts | Actual zero | Durable, resolution required | Preserve success/zero, prominently expose conflicts; block new jobs |
| Script succeeds but final save exhausts retries | Actual zero retained | Failed, last durable state retained | Overall failure; foreground nonzero persistence error |
| Script fails | Actual nonzero/signal retained | Independently recorded | Preserve user failure/exit code; show any save error separately |
| CLI timer expires | Record actual termination details | Final save attempted | TIMEOUT after finalization; do not mislabel platform expiry |
| Cooperative cancellation | Record actual termination details | Final save attempted | Cancelled after finalization; request acceptance is not completion |
| Startup conflict | Not executed | Existing state unchanged | WORKSPACE_CONFLICT; explicit resolution/resubmission |
| Native force, crash or platform termination | May be unavailable | Final save not guaranteed | Show verified backend cause; retain last durable state and known status |

## Shared-host execution order

1. Select the project/compute image and an empty or already-shared workspace.
2. Record a unique host intent. Reuse an existing named RWX claim, or build/start
   a native workflow with an Argo Suspend node to retain a new project RWX claim.
   Record every acknowledged volume run before proceeding; do not retry an
   ambiguous submission blindly. The suspended node creates no compute keeper.
3. Submit the reserved CPU host service with its server image and named claim.
   The host waits for acknowledgement, validates the raw Bound/RWX claim and
   session owner, checks the actual mount, and initializes its workspace marker.
   A new workspace root restores its saved artifact head; an existing live root
   remains authoritative.
4. Install private SDK/session configuration and bare Slurm-command wrappers in
   the ephemeral host home. Start key-only SSH and optionally the loopback editor;
   publish only the public host key and readiness metadata. Start one incremental
   S3 backup worker for the live shared tree.
5. Connect through the authenticated HTTPS/WebSocket proxy and pinned SSH tunnel.
   Use desktop VS Code Remote SSH with the exported configuration, or the tunneled
   browser editor. Edit files in the printed shared working directory.
6. Host `sbatch`/`srun` verifies session-owner health, records an immutable compute
   image revision and the current directory, then submits an independent job
   mounting the same claim. Admission rechecks storage availability atomically.
7. The compute runner checks the mount/marker and directory containment, restores
   no artifact files, executes the script, handles timers/control and streams
   output. Writes are immediately part of the shared filesystem, subject to
   application buffering and ordinary concurrent-write semantics.
8. Compute jobs record `SHARED` persistence without capturing/merging private
   artifact trees. The host periodically checkpoints changed shared files to S3.
9. Normal host stop blocks admission, drains jobs and confirms a final backup.
   Force stop retains the volume owner for recovery. Confirm native termination
   before a replacement host reuses the workspace; independent jobs may continue
   while a replacement starts if the backing volume remains alive.
10. Explicit `release-volume` confirms host termination, no active/uncertain jobs
    and a final backup after storage initialization. It atomically closes job
    admission and prevents replacement races before stopping the owner workflow.
    This can delete the session volume. A new session restores the last saved S3
    head into a new claim; changes not backed up before abrupt loss can be lost.

Reserved CPU Jobs have a verified seven-day active deadline. The deployed host
Deployment and suspended owner workflow have no observed active deadline, which
is not a guarantee of permanent retention or uninterrupted availability.
See [remote host setup](remote-host.md). The artifact-only fallback remains
available without a login host.
