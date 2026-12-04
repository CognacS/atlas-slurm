# Examples

`Dockerfile.python` provides a CPU/Python environment. `Dockerfile.cuda` provides CUDA/Python/PyTorch. Both include the isolated Atlas runner and numeric non-root user required by this deployment. Keep immutable application code outside the reserved empty `/workspace` directory.

`gpu.sbatch` requests one GPU, two CPUs, 8 GiB and ten minutes, then runs a small PyTorch GPU calculation through `srun`. Its directives are standard Slurm syntax; the selected execution environment must provide PyTorch/CUDA.

```sh
atlas init
atlas build --template cuda -t gpu-example .
atlas sbatch /path/to/gpu.sbatch
```

The first submission creates `main` automatically. Output is `gpu-JOBID.out` in that workspace. Both templates built and passed live startup probes. The initial dedicated-pool smoke test remained queued and was cancelled. A later shared-pool NVIDIA L40S job and CPU readback both passed; see [GPU persistence scripts](gpu-persistence/README.md) and the test report. See the main README for installation, custom image requirements and supported command options.

`Dockerfile.remote` provides the optional SSH login host and code-server browser
editor. Build it from the repository root with
`atlas build -f examples/Dockerfile.remote -t remote-login .`; its companion
`.dockerignore` restricts the context to package inputs. It is separate from the
training image. Follow [remote host setup](../docs/remote-host.md) for the required
durable RWX storage, routing, authentication and lifecycle details.
