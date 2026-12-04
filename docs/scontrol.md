# Inspecting one job with scontrol

Run `atlas login` first, then inspect a CLI or native Atlas job ID:

```sh
atlas scontrol show job JOB_ID
atlas scontrol show job JOB_ID --project my-project
atlas scontrol show job JOB_ID --json
```

Global `--json` and `--project` also work before scontrol. The same command is available in the interactive shell without the atlas prefix. Only show job is implemented; updates, holds, requeue, node management and job-step inspection remain deferred. Unknown operations and malformed IDs fail clearly.

## Readable output

The default is Slurm-style Key=Value lines. For illustration:

```text
JobId=… NativeId=… JobName=training
   UserId=alice Project=my-project Partition=shared-a40
   JobState=RUNNING Reason=N/A
   SubmitTime=… StartTime=… EndTime=N/A
   RunTime=00:12:34 TimeLimit=02:00:00 NativeTimeLimit=…
   NumNodes=1 NumCPUs=4 GPUs=2
   ReqMem=16.0GiB CPULimit=8 MemLimit=…
   NodeList=… Visibility=core+history
```

This is a schema example, not a live transcript. Unknown fields display N/A. Values containing whitespace, newlines or terminal control characters are quoted/escaped so metadata cannot silently inject extra output lines or terminal formatting. Timestamps include an explicit UTC offset.

Readable Core records can belong to you or a colleague in an accessible project. Fresh unit monitoring can provide partial details for colleagues whose projects deny Core run-list access, as in squeue. This broad show-job visibility is separate from sstat's own-job restriction. Source permissions remain unchanged.

## Requests, limits and timing

NumCPUs, ReqMem and GPUs describe the retained CLI request when present, otherwise the observed native reservation. NumCPUs can be fractional for native Atlas jobs. JSON preserves applied native requests separately under applied_requests, as well as resource_requests and resource_limits. CPULimit and MemLimit describe the observed native limits, not the current profile defaults. Resource quantities are parsed from Core number/format objects, Kubernetes strings and monitoring values with verified units. No cluster quantities or memory-limit multipliers are hardcoded.

For example, one live verified job requested 256 MiB but had an observed native limit of approximately 281.6 MiB. Those are different fields and remain distinct.

RunTime, execution timestamps and exit status reuse sacct's accounting projection. They use actual container timestamps when available and retained runner boundaries otherwise; creation time is not substituted for execution start. TimeLimit prefers a requested CLI timer, otherwise the observed native deadline. NativeTimeLimit preserves the separate native cap. JSON records the original numeric values and sources. See [sacct](sacct.md) for retry, signal, elapsed-time and persistence semantics.

Reason is an explicitly reported scheduling reason when available. It is not guessed from free resources or translated into Slurm Priority/Resources labels. NumNodes and NodeList use observed placement or the managed single-node request where known. Atlas account names are not Unix UID/GID numbers; no numeric identity is invented.

## Managed job details

When retained CLI metadata is readable, additional lines show:

- Image, ImageRef and ImageRevision from the job's pinned snapshot, rather than the image's latest build.
- Workspace, WorkspaceId, WorkspaceStatus and WorkDir. WorkspaceId survives deletion. A workspace label is shown only when retained or resolvable; a missing/deleted workspace is not replaced with main.
- StdOut and StdErr. Unredirected foreground streams show client; SavedStdOut and SavedStdErr identify their recorded recovery files.
- ExitCode, ScriptExitCode and Persistence. An overall wrapper failure can coexist with successful training if the workspace save failed.

Recorded paths and workspace information describe the job context; they do not prove that the workspace or output files still exist now. Runtime/container snapshots, script contents and environment variables are not printed.

## Visibility and missing data

Visibility records which sources contributed: core, core+history, history, combinations supplemented by monitoring, or monitoring-only. The native run ID joins Core/history/monitoring observations. Core lifecycle and identity win over delayed monitoring observations; supplementary data fills gaps. A function reference can recover a CLI alias when storage history is unavailable.

A terminal retained-only record can still show its recorded outcome. A retained RUNNING/COMPLETING state without a current native record becomes UNKNOWN and does not display an advancing runtime. JSON preserves recorded_state and native_observed so this distinction is explicit. Fresh monitoring can establish current pod state while keeping Core visibility separate.

Monitoring-only jobs retain the native ID and reported project/owner labels, shortened owner display, phase, queue/profile, resource reservations/limits and nodes where exposed. These labels can be lossy. Their unreadable job name, execution timestamps, timer, image/workspace, exit and persistence details remain unknown. Synthetic unidentified-GPU-use rows have no job ID and cannot be inspected as real jobs.

Resource samples are deduplicated by container/resource identity. Contradictory replica values, wrong units, invalid quantities and conflicting node attribution remain unknown. A complete CPU/memory total requires all observed containers to contribute that field. GPU counts require integer quantities. The first implementation reports normal container reservations, with the same effective init/sidecar and physical-sharing limitations documented for [sinfo](sinfo.md).

Metadata uses the existing saved monitoring session and SDK-discovered namespace. Requests and limits are tagged before PromQL set union so identical label sets do not discard a family. Their raw-selector source ages are checked separately because timestamp() drops metric names. Stale or missing limits do not discard otherwise fresh identity and requests. The client freshness bound is the shared 120-second policy, not a cluster setting. Existing squeue calls retain their two-query metric budget; optional detailed metadata adds one limit-freshness query.

Monitoring failures retain readable Core/history details with a warning. A fully readable job does not require monitoring to succeed. Complete project permission denials are silent in the human view and recorded in JSON; partial pagination preserves readable records with diagnostics. Explicit --project restricts Core queries to that original name and monitoring matches to its sanitized label. Original names can collide after sanitization; labels are never an authorization source.

## JSON and security

JSON is an explicit object containing job, warnings, denied_projects, observed_at and scope. The job includes accounting fields, source visibility, resource requests/limits, selected managed metadata and a bounded monitoring projection. Unknown fields are null or absent where that source cannot provide them. It is this CLI's schema rather than Slurm's JSON schema.

Inspection reads Core and retained history without reconciliation, per-job refresh/log downloads or remote job-state writes. It does not create missing state artifacts, and it does not share the cancellation path. Existing artifact/history enumeration can still affect latency for large projects; --project narrows that work.

The projection excludes raw Core/Kubernetes snapshots, secret/config-map payloads, scripts, arguments and environment variables. Original account/project labels, IDs, image references, paths and node names are still sensitive project information; protect exported output. Monitoring visibility does not grant file, log, cancellation or update rights. See [security](security.md).
