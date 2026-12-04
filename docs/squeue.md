# Viewing jobs with squeue

Run `atlas login` first, then:

```sh
atlas squeue
atlas squeue -u fziliotto
atlas squeue -t R,PD
atlas squeue -p shared-a40
atlas squeue --project my-project
atlas squeue -j JOB_ID
atlas squeue --json
```

The default view combines jobs from every Core project your account can read with active batch jobs exposed by your unit's monitoring service. It can therefore show colleagues' jobs even when you cannot read their projects through Core. It does not grant permission to inspect their scripts, logs or files, or cancel their jobs. Jobs in other units are outside the monitoring scope.

## Columns

| Column | Meaning |
| --- | --- |
| JOBID | Full CLI job ID for managed jobs; otherwise the native Atlas run ID. A synthetic row has N/A. Both IDs remain in JSON and either works with the job filter. |
| PARTITION | Reserved/shared queue policy plus GPU model, matching sinfo. Multiplicity is shown in GPUS. CPU profiles currently have N/A because CPU partition definitions remain deferred. |
| NAME | Submitted job name when readable through Core; otherwise N/A. |
| USER | Core's owner converted to the monitoring label spelling, or the reported monitoring owner label, with a final `fbkeu` removed. For example `fziliottofbkeu` becomes `fziliotto`. Original account/label values remain in JSON. |
| ST | R: running; PD: pending/submitting; CG: completing when explicitly reported; UNK: unknown. Other unrecognized Atlas lifecycle states retain their names. A cancellation request alone is not proof of completion. |
| TIME | Execution duration as `[days-]HH:MM:SS`, using a runner start time or confirmed container start. Pending jobs show zero. Creation time is never substituted for execution start. |
| TIME_LIMIT | Requested CLI limit if specified, otherwise an observed native Atlas deadline; N/A if neither is readable. JSON keeps both values and their source. |
| NODES | Observed node count, or the supported single-node request for managed jobs. N/A when unknown. |
| GPUS | Current pod GPU requests when monitoring exposes them; otherwise the readable Core/CLI reservation. Pending requests are not necessarily allocated hardware. JSON retains the Core reservation separately. |
| NODELIST(REASON) | Observed node names, or a reported scheduling reason in parentheses; N/A when unavailable. No scheduling reason is invented. |
| PROJECT | Original Core project name when readable; otherwise the sanitized monitoring label, which may have lost punctuation. |

A running pod does not prove that the user's training command has begun: setup may still be running. Monitoring-only jobs commonly have N/A for NAME, TIME and TIME_LIMIT. This is a partial view of a real job, not an error.

## One job, combined information

Core and monitoring can report the same job, whether it belongs to you or a colleague in a shared project. The native Atlas run ID joins those records into one row. Core supplies the primary identity and lifecycle; monitoring adds missing fields and current pod resource observations. JSON retains both source names and the monitoring record. A terminal Core record is not revived by a delayed monitoring scrape.

Account and project labels are lowercased and stripped of characters other than ASCII letters, digits and hyphens by Core. This is lossy: different original names can share a label. Short displayed owner names are never used as job identity or authorization. An exact native run ID joins jobs; no username-based job deduplication occurs.

## Unidentified GPU use

When fresh monitoring attributes allocated GPU requests to an owner and partition but some cannot be matched to an identifiable Core batch run, squeue shows one additional row for that owner and partition:

```text
JOBID  PARTITION   NAME                    USER   ST   GPUS
N/A    shared-a40  [unidentified GPU use]  alice  UNK     1
```

This row accounts for a positive difference; it does not assert that a real job exists, that there is exactly one workload, or that work is pending. It cannot be cancelled by an invented ID. Totals come from the same unit-scoped pod labels and container GPU requests, not utilization percentages, quota headroom or cluster-wide capacity. Running/Pending pods with assigned nodes count as allocation. Unbound pending requests do not create residual rows. Scrape replicas are deduplicated and conflicting counts suppress uncertain residuals. Unknown owner/profile/queue attribution cannot be invented.

Differences are computed before applying filters, so hiding a known job does not create an unidentified row. A synthetic row can span several projects; if no single project can be established, PROJECT is N/A and it is excluded by a project filter. Metrics without enough owner/profile labels cannot be attributed and are outside this reconciliation.

## Pending jobs and coverage

Core exposes individual queued jobs in projects you can read. Monitoring identifies pending jobs once a pod exists. Available pre-pod queue metrics provide aggregate counts, but a complete individual listing of other users' queued jobs without Core project access remains unavailable. UNK rows do not fill that gap.

Monitoring queries use the SDK-discovered unit namespace and the saved Grafana session. Underlying samples must be no more than 120 seconds old, using the same client freshness policy as sinfo. One evaluation time is used for the monitoring families; Core and monitoring are separate observations rather than an atomic scheduler snapshot. These are GPU reservation observations, with the same limitations around effective init/sidecar requests and physical sharing described for sinfo.

If monitoring cannot be used, readable Core jobs are still shown, with a warning that unit visibility is incomplete. Authentication/backend failures while listing Core projects or runs remain errors. Neither path opens a browser automatically.

## Filters, empty results and JSON

Supported filters: `-j/--jobs`, `-u/--user`, `-t/--states/--state`, `-n/--name`, `-p/--partition`, and `--project`. Most accept comma-separated values; project selects one name. State filters accept short or full forms, such as `R`/`RUNNING`, `PD`/`PENDING`, and `UNK`/`UNKNOWN`. Invalid state names are rejected. Owner filters accept the displayed name, original Core owner or monitoring owner label.

An empty table prints its header only. `-h` or `--noheader` suppresses the header; use `--help` for help. `--json` works before or after squeue and returns an object containing `jobs`, `warnings`, `scope`, `observed_at` and `limitations`. An empty result has `jobs: []`. This replaces the earlier bare JSON array so incomplete visibility is represented explicitly. Unknown values are JSON null and table N/A.

Custom formats, watch/refresh and complete cross-project pending visibility remain deferred.

## Performance and security

Known permission-denied Core projects are skipped before catalogue and run-list requests; monitoring can still contribute jobs from them. Use `--refresh-access` when project permissions change; see [permission caching](permission-cache.md). This cache does not contain job results or grant access.

Queue inspection reads catalogue state without per-job reconciliation, refresh or log downloads. It uses each project's paginated run listing for current lifecycle information and keeps unacknowledged submission intents visible. The three monitoring families share one vector request plus a source-freshness query. No background refresh, cross-process result cache or shared HTTP-session threads were added. Explicit `--project` avoids Core reads for other projects.

Observed live checks on 2026-12-03 took 8.184 and 7.108 seconds, returning six monitoring-only jobs and eight requested GPUs without warnings. The instrumented second check spent 5.721 seconds gathering Core jobs and 1.065 seconds gathering monitoring; these figures are observations, not a latency guarantee or a controlled before/after comparison. A final installed-entry-point check took 4.081 seconds and returned the same six running jobs/eight GPU units, with node information, no warnings and empty stderr. These varying durations include backend/network effects. Active counts change over time. Tests verify one project run-list call independent of managed-job count and two metric queries rather than one query per job/family.

Output can reveal colleagues' account labels, project labels, GPU reservations, pod identifiers and node names. JSON contains more detail than the table. Protect captured output and share it only with appropriate audiences. The same saved-session protections as sinfo apply; see [security](security.md) and [authentication](authentication.md).


## Table sorting

Use `-S/--sort` and the command-specific Slurm environment default to order rows. Numeric values sort numerically; unknowns remain last. Readable column names support Atlas-specific GPU/quota fields. JSON ignores table sorting. See [sorting options and defaults](table-sorting.md).
