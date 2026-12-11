# Work in an interactive allocation

Start the CPU host and complete local `login` first. The allocation shares its
workspace and user home. You can start it locally and connect directly; opening
a host terminal first is unnecessary.

## Start and connect

At the local Atlas prompt:

```text
salloc --gpus=1 -c 2 --mem=4G -t 01:00:00 --no-shell
job connect @lastint
```

The first launch prepares an SSH-capable image derivative if needed. The CLI
waits for readiness and handles the CPU-host jump. On the host, the same `salloc`
command can be run directly in its SSH terminal.

In the allocation terminal:

```sh
nvidia-smi
cd ~/my-project
```

A repository cloned on the host is already present. Saved changes here are visible
to the host and other jobs selecting the same workspace. Install the project's
packages in a shared user environment; PyTorch is not preinstalled by default.

## Connect with SSH or an IDE

From a normal laptop terminal, use the printed fixed target:

```sh
ssh atlas-PROJECT-lastint
```

Replace `PROJECT` with the project name. In VS Code, choose **Remote-SSH: Connect
to Host…** and select that target. Other SSH-compatible IDEs use the same target.
To register it on a new connecting machine, run `job connect @lastint --ssh-config`
at that machine's local Atlas prompt.

`@lastint` selects your latest interactive submission, including an ended one.
It does not choose an older running job. An existing SSH connection stays on its
original allocation. See [SSH integration](../reference/ssh.md).

## Notebook and debugging work

Inside the allocation, install your project packages and `ipykernel` in the desired
shared environment. Enable Python/Jupyter support in the remote IDE and select
that environment as the notebook kernel. Kernels, terminals and debuggers run in
the compute allocation; this IDE workflow does not require starting browser-facing
JupyterLab or configuring a browser tunnel.

A host submission captures its activated shared venv/Conda environment. A laptop
submission does not upload the laptop's activation. Activate or select the shared
environment after connecting. Native SSH identities, SDK credentials and IDE server
state stay private to the container; a new allocation can need server installation.

## Immediate shell and controlling shell

For an immediate compute terminal, use:

```text
srun --pty --gpus=1 -c 2 --mem=4G -t 01:00:00 bash
```

Without `--no-shell`, `salloc` starts a controlling shell on the submitting machine
with the job ID set. `srun` commands from it use that allocation. In a normal laptop
shell, spell them `atlas srun`; on the host use bare `srun`. Within compute SSH,
the allocation's `srun` shim runs steps inside that allocation.

Leaving the controlling `salloc` shell or finishing the initial `srun --pty`
command releases the allocation. SSH transport failure leaves it reconnectable.
`sbatch` retains batch semantics and does not create a managed interactive service.

## Finish or reconnect

Closing SSH or an IDE leaves a `--no-shell` allocation running. At the local Atlas
prompt, or directly in the host terminal:

```text
scancel @lastint
```

Interactive allocations default to and are capped at 12 hours. Shorter requested
or verified native limits win. Reconnecting does not reset the deadline. The CPU
host must remain available for laptop connections. An expired or cancelled job
cannot be revived by re-registering its target; start a new allocation.
