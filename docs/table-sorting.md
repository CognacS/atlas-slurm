# Sorting squeue and sinfo tables

Run `atlas login` first. Use `-S` or `--sort` with comma-separated keys. The first key has highest priority. Prefix a key with `+` for ascending (the default) or `-` for descending.

```sh
atlas squeue --sort=P,i
atlas squeue --sort=-GPUS,USER
atlas squeue --sort=-TIME,JOBID
atlas sinfo --sort=-AVAILABLE,PARTITION
atlas sinfo --sort=-GPU-IDLE,PARTITION
```

When the value begins with a minus, use `--sort=-FIELD` or `-S-FIELD`, so argument parsing does not interpret it as another option. Sorting changes display order only; it does not change scheduling, resource selection or job priority and adds no remote queries.

## User defaults

`SQUEUE_SORT` and `SINFO_SORT` select defaults. An explicit `--sort` overrides the corresponding variable; the commands do not share defaults. Unset/empty variables preserve the existing Atlas ordering. For example, in a POSIX-compatible shell:

```sh
export SQUEUE_SORT='P,-GPUS,i'
export SINFO_SORT='-AVAILABLE,P'
atlas squeue
atlas sinfo
```

Set these variables in your shell's environment configuration to retain them across sessions. Other shells have their own environment syntax. These are the standard Slurm variable names, so setting them globally also affects native Slurm commands; Atlas-specific column names will not work there. Use per-command variables or shell wrappers if you use both tools.

## Supported keys

Single-letter Slurm codes are case-sensitive. Readable column names are Atlas extensions and are case-insensitive.

| Table | Slurm codes | Readable names |
| --- | --- | --- |
| squeue | `P` partition, `i` job ID, `j` name, `u` user, `t` compact state, `M` elapsed time, `l` time limit, `D` nodes, `N` allocated node list | `PARTITION`, `JOBID`, `NAME`, `USER`, `ST`/`STATE`, `TIME`, `TIME_LIMIT`, `NODES`, `NODELIST(REASON)`, `GPUS`, `PROJECT` |
| sinfo | `P`/`R` partition, `a` availability, `l` time limit | `PARTITION`, `AVAIL`, `TIMELIMIT`, `AVAILABLE`, `QUOTA`, `QUOTA_USED`, `QUOTA_TOTAL`, `GPU-IDLE`, `GPU-TOTAL` |

Numbers and durations sort by their underlying values, not formatted text: 10 GPUs sort after 2 in ascending order. `TIME_LIMIT` uses the requested limit, falling back to the known native limit. `QUOTA` sorts by utilization fraction, such as 1/2 above 2/10; `QUOTA_USED` and `QUOTA_TOTAL` sort the corresponding counts. A zero denominator has no known utilization fraction. TIMELIMIT remains unknown when Atlas has not exposed a verified partition limit.

Unknown values sort last in either direction. A synthetic monitoring row without a job ID is unknown for JOBID sorting. For native code `N`, a pending reason is not treated as a node name; the explicit `NODELIST(REASON)` key sorts the displayed node/reason text. Job IDs are Atlas textual IDs, not Slurm integer IDs. Text uses lexical ordering; exact natural host-name collation is not emulated. State sorts use the displayed compact state labels. Equal keys retain the previous deterministic Atlas order.

## Boundaries

Without a selected sort, squeue retains project/ID/user/partition ordering and sinfo retains policy/GPU-flavor ordering. We do not fabricate Slurm's unavailable priority or configuration order. `p` (scheduling priority) is not `P` (partition); `p`, `Q`, `U`, `#P` and other unsupported codes fail with a readable list of accepted keys. Invalid lists are rejected before Core initialization. An inherited native default such as `P,t,-p` must be changed to supported fields before using it with this CLI.

JSON ignores table sort flags and environment defaults, matching native Slurm's documented JSON behavior. The result remains in its existing order. The legacy `sinfo --capabilities` / `--type cpu` view is not a partition table; table sorting there is rejected rather than silently ignored. Unset SINFO_SORT for those views if necessary. sacct and sstat sorting are unchanged.

Sources: [Slurm squeue](https://slurm.schedmd.com/squeue.html), [Slurm sinfo](https://slurm.schedmd.com/sinfo.html). See investigation and verification.
