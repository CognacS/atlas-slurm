# Reserve an interactive allocation with salloc

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

At the local Atlas prompt, after starting a host:

```text
salloc --gpus=1 -c 2 --mem=4G -t 01:00:00 --no-shell
job connect @lastint
```

The host and allocation share files. The local SSH connection jumps through the
CPU host automatically; no host terminal session is required first.

`--no-shell` leaves the allocation running when SSH/your IDE disconnects. Cancel
it with `scancel @lastint` when finished. Without this flag, `salloc` starts a
controlling shell on the submitting machine; leaving it releases the allocation.

Interactive allocations default to and are capped at 12 hours. A shorter requested
or verified native limit wins; reconnecting does not reset the deadline.

See [interactive jobs](../../guides/interactive-jobs.md) for SSH/IDE targets,
`--pty`, notebooks and reconnection behavior.
