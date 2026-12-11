# Cancelling jobs with scancel

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

Run `atlas login` first. Replace `JOB_ID` with the actual CLI or native Atlas ID shown by `squeue`; it is not a keyword to type.

```sh
scancel JOB_ID
scancel FIRST_JOB_ID SECOND_JOB_ID
scancel JOB_ID --project my-project
scancel JOB_ID --quiet
scancel JOB_ID --force
scancel JOB_ID --json
```

The interactive shell accepts the same commands without the `atlas` prefix. Global `--project` and `--json` also work before `scancel`.

## Finding the job

Normally the CLI finds the project automatically, searching the locally selected project first and then other accessible projects. Optional `--project` restricts the search to that project and avoids account-wide discovery. Each searched project's Core list and retained CLI history are read once per invocation and reused for all requested IDs. History lookup is read-only; cancellation reconciles only the selected managed job. Explicit cancellation checks current permissions and does not consult the `squeue` permission-denial cache.

Only your own jobs can be cancelled by this command. Ownership must match Core's authenticated account exactly, using the native creator and/or the owner stored at submission. Conflicting owners and unknown legacy owners are rejected. Shortened display names, monitoring visibility and project membership do not establish ownership. Administrative overrides are not implemented.

## What cancellation does

For a running managed job, normal cancellation records a cooperative stop request. The runner polls for it, resumes a suspended process group, sends `SIGTERM`, and allows up to 30 seconds for exit before sending `SIGKILL`. It then attempts the final workspace save using the workspace's configured retry policy. This is asynchronous: the command does not wait for termination or saving. The 30-second grace and polling interval are client behavior, not queried cluster configuration. Already running jobs retain the runner version packaged when submitted; rebuilds of the CLI do not update that injected code.

For a queued or otherwise not-yet-started managed job, cancellation fences the intent so user code cannot start. A bound native run is stopped/deleted through the SDK. An uncertain submission acknowledgement remains fenced for later correlation. Writer protection is released only after confirmed completion or acknowledged deletion of an unstarted run, not simply after a network failure.

A job submitted outside this CLI has no managed workspace-saving protocol. Normal cancellation requests its native Atlas stop through the SDK. We do not download its logs or run our save procedure. A managed job whose history is unavailable is rejected rather than silently treated as an unmanaged job.

`--force` requests native stop for a managed job without waiting for its cooperative final save. Unsaved changes can be lost. It does not guarantee immediate termination or mean an immediate `SIGKILL`: Atlas controls native teardown. If a submission has no known native ID yet, the fenced intent remains until correlation; force cannot stop an unidentified run.

A script that has already exited and is finalizing its save is not retroactively made cancelled by the runner. Native force can still interrupt that save. Failures after an intent was recorded may leave cancellation pending; inspect the job before retrying.

## Output and exit status

Successful cancellation prints nothing by default, like Slurm. Readable per-ID errors go to stderr. All explicitly listed IDs are attempted even if another fails; repeated IDs and CLI/native aliases of an accepted request are not sent twice. A zero exit status means every request was accepted or explicitly ignored with `--quiet`, not that every job has stopped or saved successfully. Use `squeue`, `scontrol show job` or `sacct` to observe the outcome and persistence status.

An already-finished job is an error unless `-Q` / `--quiet` is supplied. Quiet does not suppress unknown IDs, ownership failures or backend failures. Unknown IDs are reported as unmatched accessible IDs; if projects could not be searched, that limitation is included rather than claiming the job does not exist.

`--json` returns a `jobs` array with `requested_id`, `ok` and either a request receipt (`job`, `project`, `status`) or `error`. It emits no additional human messages for per-ID errors. Any per-ID failure returns status 1; command-level parsing/setup failures are also nonzero. Backend errors use safe summaries rather than raw transport payloads.

## Compatibility boundaries

Space-separated parent-job IDs, quiet success and `-Q` follow [Slurm scancel](https://slurm.schedmd.com/scancel.html). The optional project selector, JSON receipt and `--force` are Atlas extensions. Slurm's `-f` means full signal delivery, so it is deliberately not an alias for force here. Arbitrary signals, arrays, step IDs, selection filters and privileged cancellation remain deferred.

Ownership checks are a cooperating-client safeguard, not an access-control boundary over shared S3 state. Core and storage policies remain authoritative; an authorized project writer can modify shared catalogue objects outside this command. See [security](../security.md).
