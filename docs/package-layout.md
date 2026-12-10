# Source layout

The package is grouped by functionality. CLI commands remain unchanged.

- `cli/`: Command-line interface and stable console-script entry point.
- `jobs/`: Job submission, scheduling views and workload execution.
- `hosts/`: Remote host lifecycle and private control operations.
- `ssh/`: Authenticated SSH connections, keys and forwarding.
- `storage/`: Shared workspaces, transfers, checkpoints and recovery.
- `monitoring/`: Monitoring authentication, capacity and metrics.
- `backend/`: Atlas SDK and registry integration.
- `common/`: Small shared configuration, errors and packaging helpers.

Keep helpers beside their feature unless several independent groups use them.
`common/` is deliberately small; it is not a catch-all for business logic.

Remote jobs receive the bundled runtime; hosts cache the full control package.
Both archives preserve this directory structure. Tests exercise packaged imports
as well as CLI behavior. The console entry point remains `slurm_atlas.cli:main`.

Three small root-level compatibility entry points (`ssh_transport.py`,
`last_ssh.py`, `editor_ssh.py`) keep previously generated SSH configurations and
helpers working across upgrades. They delegate to `ssh/`; implementation code
belongs in the feature folders. Removing these bridges would strand an existing
connection before it can refresh its configuration.
