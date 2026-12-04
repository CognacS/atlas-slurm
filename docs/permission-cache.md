# Permission cache for squeue

Implemented as F-015. A project may appear in the account's project list while denying access to its runs. After observing a complete run-list denial, `squeue` remembers it locally for one hour. On later invocations, it skips that project before any catalogue or run-list requests. Both fresh and cached permission skips are silent in `squeue`; routine bookkeeping does not add messages to the job list.

```sh
atlas squeue
atlas squeue --refresh-access
```

The second command ignores existing denial hints for that invocation. A successful read removes the old denial; a fresh denial renews its timestamp. Entries also expire automatically after one hour. The normal project-list request still runs so that authentication and discovery of new projects stay current.

The cache is separate for each Core endpoint, SDK authentication profile and account. A refreshed JWT for the same account retains the same scope. Opaque credentials use a digest; changing them starts a fresh scope. No credentials or raw JWTs are stored. Cache files contain only a format version, project name and denial timestamp, under hashed scope/project paths.

Files live under `$XDG_CACHE_HOME/slurm-atlas/permissions`, normally `~/.cache/slurm-atlas/permissions`. Atomic per-project writes avoid a shared index and use private file permissions. An unavailable or corrupt cache is treated as a miss, so it cannot break job inspection. `.atlas` continues to contain local choices only.

Only run-list `ForbiddenError` results are remembered. Network failures and other authentication/backend errors are not cached as permission denials. If some results are readable before a later page is denied, the project is not cached as entirely inaccessible. Explicit job lookup/cancellation, `sacct` and `sstat` continue to check current permissions directly.

## Queue output

An empty table prints its header only. `squeue -h` / `--noheader` prints nothing when empty; JSON output is an object containing `jobs: []`, warnings and visibility details; see [squeue](squeue.md). Unlike `--noheader`, command help uses `squeue --help`. Other commands retain their existing empty-result behavior. Query failures still report errors.

This matches the header-before-rows behavior in [upstream Slurm print_jobs_array](https://github.com/SchedMD/slurm/blob/master/src/squeue/print.c) and the [documented --noheader option](https://slurm.schedmd.com/squeue.html).
