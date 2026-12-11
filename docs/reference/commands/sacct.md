# Viewing job history with sacct

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

Run `atlas login` first to configure authenticated Core access. This command uses Core and the project's retained CLI history; it does not query Grafana or require a monitoring session.

```sh
sacct                         # Your jobs across readable projects
sacct -a                      # All owners in readable projects
sacct -u alice                 # A displayed owner name
sacct -u alice@fbk.eu          # An exact original account name
sacct -j JOB_ID                # CLI or native Atlas ID
sacct -s FAILED,TIMEOUT
sacct -r shared-a40
sacct --project my-project
sacct --name training
sacct -n                       # No column header
sacct --json
```

The user default and short options follow [Slurm sacct](https://slurm.schedmd.com/sacct.html): `-a/--allusers`, `-u/--user`, `-s/--state`, `-r/--partition`, and `-n/--noheader`. State, user, job, name and partition filters accept comma-separated lists. Project selects one project. `--allusers` and `--user` are mutually exclusive. Short/full state names are case-insensitive, so `-s CD` and `-s completed` both select completed jobs. Invalid state names fail explicitly. `--json` and `--project` work before or after the command.

## Whose jobs are shown?

By default, the original owner must exactly match Core's authenticated account name. A similar-looking shortened display name is not enough. This applies even when a shared project contains colleagues' jobs.

`-a` includes every owner whose job records you can read through Core or that project's CLI history. `-u` replaces the default owner selection. It accepts original account names or the shortened display names used by squeue. Those shortened names can collide, so use the original account spelling when an exact selection matters. Owner display uses Core's lowercase/alphanumeric/hyphen label spelling and removes a final `fbkeu`.

Core permission checks still apply. The command checks project permissions directly rather than using squeue's permission-denial cache. Routine full-project denials are silent in the table and appear under `denied_projects` in JSON. Partial pagination denials produce a warning while preserving already readable records. Network/authentication failures while reading Core propagate as errors. Historical monitoring cannot recover jobs from projects Core denies, even if squeue can show their current GPU activity.

New submissions retain their authenticated owner in the existing remote job record, and the runner carries it into the final archive. Existing records recover their owner from Core whenever the native record is available. If an old archive has no owner and Core no longer has the run, it is excluded from the default view with a warning. `-a` includes accessible unknown-owner records with USER=N/A. Nothing is silently attributed to the current account, and inspection does not rewrite old archives.

## Columns

```text
JOBID  JOBNAME  PARTITION  USER  STATE  ELAPSED  TIMELIMIT  EXITCODE  GPUS  PROJECT
```

| Column | Meaning |
| --- | --- |
| JOBID | Full CLI job ID for managed jobs; otherwise the native Atlas run ID. JSON keeps both, and either works with `-j`. |
| JOBNAME | Submitted CLI name when retained, otherwise the native Core name. |
| PARTITION | Reserved/shared policy plus GPU model, using the same verified profile mapping as sinfo. CPU partition definitions remain deferred, so these may be N/A. |
| USER | Shortened owner display. Original owner is preserved in JSON. |
| STATE | Full lifecycle name: COMPLETED, FAILED, CANCELLED, TIMEOUT, RUNNING, PENDING or COMPLETING where known. Other Atlas states remain explicit. |
| ELAPSED | `[days-]HH:MM:SS` from primary-container execution timestamps. Pending jobs without an execution start show zero; unavailable values are N/A. |
| TIMELIMIT | Requested CLI limit if specified, otherwise the observed native deadline. JSON keeps both values and their source. |
| EXITCODE | Overall wrapper/container outcome in `exit:signal` form. `0:0` means normal success; `1:0` means exit status 1; `0:9` requires an explicitly observed signal 9. |
| GPUS | Historical GPU reservation from the retained request or native job template, including Core's number/format quantity representation. Today's profile size is not substituted for historical GPU counts. |
| PROJECT | Original Core project name. |

Unknown values are N/A in the table and null in JSON. No native time limits, cluster quantities, exit codes or owner names are hardcoded.

## Combining Core and retained history

A native run ID joins Core and CLI history into one row. The CLI ID and submitted name remain primary for managed jobs. A function reference can also join an unacknowledged submission intent to its native run. Retained-only rows remain available after Core removes the native record, provided the project and its state artifact remain accessible. Keep the reserved `slurm-atlas-state` artifact: deleting it removes CLI history and workspace state.

Saved final outcomes retain specific CLI timeout, cancellation and persistence failure states that Core may report only as ERROR. A native failure is not hidden by a saved CLI success. JSON exposes both `core_state` and `cli_state` for differences.

Primary-container start and termination timestamps are preferred for elapsed time. With multiple attempts, the interval spans the first observed start through the last observed termination; it is not the sum of GPU usage time. Run creation and Kubernetes Job creation/start timestamps are not treated as actual execution start. If only CLI history remains, retained runner `started`/`finished` times provide an interval covering user execution and final persistence; restoration before `started` is excluded. JSON identifies `elapsed_source` as container or runner. Missing or ambiguous boundaries remain unknown.

Sidecar/init-container exits are not substituted for the primary process. Multiple attempts require a reliable finish ordering to select the final exit. A running retry does not display a prior attempt's exit as its final EXITCODE. Older reconciled records can contain fallback exit values; these are not treated as observed exits when the original outcome cannot be established.

## Script success and workspace-save failure

The wrapper restores the workspace, executes your script and saves changes. Those stages can have different outcomes. For example:

```text
STATE   EXITCODE
FAILED  1:0
```

The corresponding JSON can contain `script_exitcode: "0:0"` and `persistence: "FAILED"`: training succeeded, but the overall wrapper failed to save its results. EXITCODE reports the overall wrapper/container result. Separate fields include `script_exit`, `script_signal`, `script_exitcode`, `wrapper_exit_code`, `container_exit_code`, `container_exit_signal`, `exit_source` and `persistence`. Native container codes can differ from a retained wrapper outcome; both are preserved. A shell-style status such as 137 is not converted into signal 9 without separate signal evidence.

## Empty output, JSON and incomplete history

An empty result prints the header only. `-n`/`--noheader` prints nothing when empty; command help uses `-h`/`--help`.

JSON is an object containing `jobs`, `warnings`, `denied_projects`, `scope`, `observed_at` and `limitations`. It is this CLI's schema. Warnings cover unavailable/corrupt CLI history, partial Core pagination and excluded unknown-owner records. A native-only project with no CLI artifact is normal and does not produce a warning. Unavailable CLI history does not discard readable Core jobs. JSON stdout stays parseable; human-mode warnings go to stderr.

This first version lists all available retained history, newest submissions first. It does not apply standard sacct's default date window or historical state-at-time selection. State filters select the current/final recorded state. Date filters, custom formats, parsable text modes and separate job-step accounting rows remain future candidates; see [the backlog](../../development/roadmap.md). Unsupported flags fail rather than being silently ignored.

## Read-only execution and security

Listing reads the paginated project run lists and retained archive objects. It does not reconcile jobs, refresh individual native records, download logs, modify project state or query monitoring. There is one authenticated account lookup per invocation and one per new submission to preserve ownership. History enumeration still requires archive-object reads; large archives and project counts can increase latency. Core and object storage are separate observations rather than one atomic snapshot.

`-a`/`-u` only filter accessible records; they do not grant rights or change cancellation/file/log permissions. JSON contains original account and project names, job IDs and outcomes, so protect exported output. Raw Core snapshots, scripts, environment variables, Kubernetes secret/config-map payloads and tokens are not included in the accounting projection. See [security](../security.md).
