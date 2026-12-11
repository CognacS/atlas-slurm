# Foreground execution with srun

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

Run `atlas login` first and select a project, image and workspace. Commands run remotely in the selected image and workspace. Shared-host jobs use live mounted files; artifact-only jobs restore a saved copy. No application code is uploaded by `srun`.

```sh
srun python3 train.py
srun -c 4 --mem 16G --gpus 1 -t 01:00:00 python3 train.py
--project my-project --image my-image --workspace experiment srun python3 train.py
```

Resource parsing is shared with `sbatch`: CPU, memory, GPU count/type, one node/task, time limit and output/error destinations use the supported Slurm syntax. Resources are resolved to an Atlas profile automatically. The job name defaults to the executable basename; `-J NAME` overrides it. Everything after the executable is passed as arguments unchanged, without joining it into a shell command. Invoke `bash -c '...'` explicitly if shell evaluation is required. Options selecting the local project/image/workspace go before `srun`.

## Waiting and output

The command queues an Atlas job and waits for execution. Submission prints `srun: job JOB_ID submitted` on stderr. Changes observed while following the job produce readable messages such as `queued / preparing allocation`, `running` and `saving workspace`; repeated polls do not repeat the same progress message. Fast jobs may pass through a phase between polls without displaying it. The CLI does not invent a queue position or scheduling estimate.

User stdout goes to client stdout and user stderr to client stderr. Progress/warnings use stderr, so redirecting stdout keeps the workload output clean. `-o` and `-e` select workspace files; paths follow the same containment rules as batch jobs. Unredirected streams have per-job recovery logs `.atlas-stdout-JOB_ID.log` and `.atlas-stderr-JOB_ID.log`. Foreground execution does not produce a default `slurm-JOB_ID.out` file. It is a byte-stream command, not a JSON result table.

The live transport is bounded. Per-stream byte offsets prevent duplicates and detect gaps. If bytes are missing, the affected stream waits rather than emitting later bytes out of order; other streams can continue. At completion the CLI replays saved logs from the last contiguous delivered offset. For example, receiving `AA` and later `CC` from a saved `AABBCC` log produces `AABBCC`, not `AACC` or duplicated output. A failed/missing final log produces an explicit warning; lossless output cannot be promised after persistence failures. Ordering is maintained within each stream, not globally across independently captured stdout/stderr. A selected combined-file tail follows that file's recorded order.

The CLI polls every two seconds and reads the native run once per poll. Terminal recovery reconciles only this job. Successful Core/log reconnection is reported once after an outage, rather than repeating an outage warning every poll. Saved output uses a temporary expiring catalogue read pin while being downloaded.

## Return status and saving

The client returns the remote command's overall exit status. For a signal exit, that is `128 + signal`. A successful command whose final workspace save exhausts retries returns 74. If the command itself failed, its exit status is preserved while save failure is reported separately. Timeout/cancellation can determine the overall result independently of the script's own exit. `sacct` and `scontrol show job` expose the separate script and persistence outcomes.

The client normally waits through final saving. Repeated Ctrl+C presses can leave the client before that outcome is known; zero status is never used to claim an unobserved cancellation/save.

## Interruptions and connectivity

- Before user execution starts, Ctrl+C requests queued cancellation and fences the intent. The client exits with nonzero status; cancellation completion may still be pending.
- While running, the first Ctrl+C reports the stored job state. Another received within one second requests task SIGINT and starts termination. The runner resumes the process group, sends SIGTERM and allows up to 30 seconds before SIGKILL if needed, then attempts final saving. Catching/ignoring SIGINT does not suppress the termination sequence.
- A further Ctrl+C during termination exits the client without waiting for remote task exit or output completion. Three widely separated status requests do not cause this exit.
- SIGHUP/SIGTERM received by the foreground client request task KILL and exit the client. This is distinct from cooperative `scancel`. Network loss alone does not request cancellation.

Local signal handlers only capture requests and receipt timestamps; backend writes occur in the following loop. A write acknowledgement is not proof of signal delivery or task exit. Runner control polling is normally five seconds, and network operations can add delay. Already submitted jobs retain their injected runner version, so updated runner behavior applies to new submissions.

If stored job state becomes unreadable, the CLI reports the job ID and an inspection command, then exits nonzero. The job may still be running. Temporary Core/log failure can be retried while stored job state remains readable. No automatic foreground reattachment or new inactivity timeout is implemented. Use `atlas scontrol show job JOB_ID --project PROJECT`, `squeue`, `sacct` and workspace log files to inspect/recover after reconnecting.

The shared `atlas file tail -f` reader stops following on Ctrl+C without cancelling training.

## Inside an existing job

Both forms below run a sequential local step in the current allocation and never submit another Atlas job:

```sh
srun python3 preprocess.py
srun python3 train.py
```

A step inherits the parent workspace, streams, environment and process group. Supported step resource options are `-n/--ntasks 1`, `-N/--nodes 1` and `-c/--cpus-per-task` no larger than the parent's allocation. These validate the existing allocation; they do not reserve new resources. Parallel/overlapping steps and unsupported resource changes are rejected. Step status is returned to the calling script; use normal shell error handling such as `set -e` if a failed step must stop the batch script. Missing/inaccessible step executables return 127/126; validation failures have readable errors without Python tracebacks.

Use `srun --pty` for an interactive SSH terminal; see [interactive jobs](../../guides/interactive-jobs.md). Ordinary foreground stdin forwarding, multiple nodes/tasks, automatic reattachment and full per-step accounting remain deferred. See [execution contracts](../../development/runner-lifecycle.md), [security](../security.md) and [Slurm srun](https://slurm.schedmd.com/srun.html).
