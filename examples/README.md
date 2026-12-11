# Examples

Run local commands at the Atlas prompt. See [Getting started](../docs/getting-started.md)
for installation and the main host/GPU development workflows.

## Dockerfiles

- `Dockerfile.python`: CPU/Python environment.
- `Dockerfile.cuda`: CUDA 12.4, Python and PyTorch 2.5.1.
- `Dockerfile.remote`: advanced legacy SSH/browser-editor image; the normal
  `host start` workflow prepares its own environment instead.

Keep immutable application code outside the reserved empty `/workspace` directory.
Choose an image compatible with the intended GPU architecture; the resource
selector does not validate PyTorch/CUDA compatibility.

## GPU batch example

```text
init
build --template cuda -t gpu-example .
sbatch /path/to/atlas-slurm/examples/gpu.sbatch
```

`gpu.sbatch` requests one GPU, two CPUs, 8 GiB and ten minutes, then runs a small
PyTorch GPU calculation through `srun`. Output is `gpu-JOBID.out` in the selected
remote workspace. The first artifact-only submission creates `main` if needed.

To choose a model, replace `#SBATCH --gres=gpu:1` with
`#SBATCH --gres=gpu:a40:1`, choosing a model shown by `sinfo`. The alternative is
`#SBATCH --gpus=a40:1`; use one GPU request form. Omitting the model lets the CLI
select based on resources and observed capacity.

For host-side submission, place the script and application files on the host and
run bare `sbatch` there. Local `sbatch` reads a local Slurm script but does not
upload the rest of the application. See [batch submission](../docs/reference/commands/sbatch.md)
and the [GPU persistence example](gpu-persistence/README.md).

The legacy remote Dockerfile can be built from the repository root with
`build -f examples/Dockerfile.remote -t remote-login .`; its `.dockerignore`
limits the context. See [host setup](../docs/guides/remote-host.md) for the normal
workflow and [storage](../docs/reference/shared-storage.md) for advanced claims.
