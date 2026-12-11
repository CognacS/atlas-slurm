# Viewing live usage with sstat

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

Run `atlas login` first, then select one or more of your running jobs:

```sh
sstat -j JOB_ID
sstat -j JOB_ID,ANOTHER_ID
sstat -j JOB_ID --project my-project
sstat -j JOB_ID -n
sstat -j JOB_ID --json
```

Both CLI and native Atlas job IDs work while their native record is accessible. Selecting both aliases produces one row. The same command is available inside the interactive shell without the atlas prefix. `--json` and `--project` work before or after sstat. Help uses `-h`/`--help`; `-n`/`--noheader` suppresses headings.

The required `-j/--jobs`, own-job scope and noheader flag follow [standard Slurm sstat](https://slurm.schedmd.com/sstat.html). Core's authenticated owner must match the requested run's owner exactly. A shortened display name, shared-project membership or monitoring visibility is not enough. Jobs without a readable current native run are never treated as proven live execution.

## Columns and units

```text
JOBID  JOBNAME  USER  CPU(CORES)  MEM  GPUS  GPU-UTIL  GPU-MEM  AGE  PROJECT
```

| Column | Meaning |
| --- | --- |
| JOBID | Full CLI ID for a managed job when known, otherwise its native Atlas run ID. JSON preserves both. |
| JOBNAME | Submitted name when retained, otherwise the Core run name. |
| USER | Shortened owner spelling used by squeue/sacct; the original owner remains in JSON. |
| CPU(CORES) | Average measured CPU usage over a two-minute window, for example 1.50 cores. It is not reserved CPUs or accumulated CPU time. |
| MEM | Latest sampled application-container memory working set, in B/KiB/MiB/GiB/TiB. It is not RSS. |
| GPUS | GPU reservation from the retained request or native job template, separate from measured utilization. |
| GPU-UTIL | Sum of latest utilization percentages over assigned GPUs. It can exceed 100%. |
| GPU-MEM | Sum of used framebuffer memory over assigned GPUs, displayed in binary memory units. |
| AGE | Age of the oldest displayed measurement, rounded up to seconds. JSON retains precise ages for each field. |
| PROJECT | Original Core project name. |

For two GPUs at 80% and 40%, GPU-UTIL is 120%, not 60%. With 100 MiB and 200 MiB used, GPU-MEM is 300 MiB. JSON retains each device's UUID, utilization percentage and used memory in bytes. These are current device measurements, different from Slurm's task-based TRES accounting/high-water statistics. They are not percentages of the account's quota.

CPU and memory cover the running application containers belonging to the parent Atlas allocation, including wrapper work such as restoration or persistence. Init-container accounting and isolated srun-step statistics are outside this first version. Our sequential srun steps share the parent container, so --allsteps and job.step identifiers are rejected rather than being presented as separately measured tasks.

## Identity and measurement sources

The existing Core/SDK adapter supplies authenticated identity, job ownership, lifecycle, reservations and current container identities. The CLI reads each project's run list/catalogue once and looks up only explicitly requested archive IDs. It does not enumerate every archive, reconcile jobs, refresh each run individually or download logs.

Live values use the same authenticated tenant monitoring client as squeue/sinfo. Core's resource-metrics endpoint can contain reservations, usage, empty responses and unit labels whose rate/aggregation semantics are not self-contained. This view instead uses the verified unit recording-rule expressions for usage, while reusing Core for identity and lifecycle. No separate authentication mechanism or SDK replacement was added.

Queries are restricted to the SDK-discovered namespace and selected native run IDs. Core's pod/container identities, pod UID and container instance are checked where available. Fresh running-pod observations gate readings. CPU takes the rate of the total CPU-seconds counter over 120 seconds; memory uses working-set bytes. The deployed GPU gauges are enriched DCGM percent and framebuffer-used MiB values; MiB is converted with 1024², not a decimal MB multiplier. Their equivalence and units were checked during metric verification.

Multiple selected jobs are queried in bounded GET batches, without limiting the total number of selected IDs. Within each batch, values, sample ages, running-pod observations and device attribution share one evaluation time. There is no background refresh loop or automatic browser login.

## Missing, stale or ambiguous data

N/A means unavailable, not zero. Zero is displayed when it is a valid measurement. JSON uses null and reports availability as available, partial, unavailable or not_running.

The client accepts monitoring samples up to 120 seconds old, using the same named freshness policy as sinfo. timestamp() applies to original metric selectors before relabeling or other processing, so query-evaluation time is not mistaken for sample time. AGE describes the monitoring sample; recording rules and upstream collection still have their own sampling cadence. A field without a matching source-age reading remains unavailable.

A newly started CPU workload needs enough samples to calculate a rate. Memory can therefore appear first while CPU is N/A. Requesting a pending or completed job returns a row with an explicit state explanation; historical readings are not shown as live. Use sacct for accounting. A retained RUNNING label without a readable native run is not proof of current execution.

Replica data is counted once. The newest source sample is used; equal-time conflicting readings remain unavailable. Missing expected container data suppresses the corresponding total. GPU totals require complete, unambiguous device coverage for the reservation. A device associated with multiple live unit runs is ambiguous and is not attributed as exclusive usage. The underlying device measurements are not established per-process accounting under physical sharing outside the visible namespace.

CPU/memory/GPU fields fail independently. If one is missing or stale, other valid fields remain visible and warnings explain the partial result. Empty payloads do not count as available metrics. Nonfinite, negative, out-of-range individual GPU utilization and overflowing conversions are rejected. Monitoring errors leave readable Core identity/reservation information intact and direct you to atlas login --status where appropriate. No raw server exception or cookie appears in diagnostics.

## JSON and access limits

JSON includes jobs, warnings, denied_projects, scope, observed_at, cpu_window_seconds, max_sample_age_seconds and measurement_source. Each row retains raw numeric CPU cores, memory bytes, GPU utilization total, GPU memory bytes, field ages, device readings, source container identities, original owner and availability/reason. Human-readable strings are also included for the table.

Routine full-project permission denials are silent in the table and recorded in JSON. A partial pagination denial retains readable results with a warning. A missing/unowned requested ID does not disclose another user's owner/project details. If some requested jobs resolve, they remain visible with a generic warning for unresolved IDs; if none resolve, the command fails clearly.

Unit-wide GPU assignment data is used internally to detect ambiguous sharing, but no other user's measurements are returned. The public command's ownership checks run before measurement queries. Monitoring visibility grants no job/file/log/cancellation rights. Original owners, IDs, pod/container identities and device UUIDs in JSON are sensitive project information; protect captured output. See [security](../security.md).
