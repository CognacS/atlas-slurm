# Environment images

At the local Atlas prompt:

```text
build -f Dockerfile -t training .
image
image training
image use training
image use training --revision REVISION
```

A successful build selects the image locally. The first artifact-only job creates
workspace `main` if needed. Add `.atlas/` to your repository's `.gitignore`; it
stores local choices, not credentials or remote file contents.

## Templates and GPU compatibility

```text
build --template python -t experiments .
build --template cuda -t training .
```

The Python template is minimal. The CUDA/PyTorch template uses CUDA 12.4 and
PyTorch 2.5.1; it differs from the default host's CUDA 13.2.1 environment. Choose a
custom compatible image for newer GPU architectures. An image never allocates a
GPU by itself; request GPUs in `srun`, `sbatch` or `salloc`.

See [example Dockerfiles](../../examples/README.md). Code belongs in the image
outside the workspace, or can be cloned/installed remotely. `build` explicitly
uploads its filtered context; job submission does not upload application code.

## Image contract

The reserved `/workspace` directory must be empty in the image. Install immutable
application files elsewhere, such as `/opt/app`. Workspaces are mounted or
restored there; they are not a union overlay over image files.

Custom compute images need `/bin/bash`, `/opt/atlas-runtime/bin/python`, the pinned
SDK/container-runtime/S3 dependencies, and numeric non-root UID/GID 1000. Follow
the supplied templates. A probe checks the contract and running immutable digest
before publication. Running and queued jobs keep their recorded image.

Builds accept context, `-f`, logical `-t` and `--template python|cuda`. Repeating a
build reuses local defaults. Supported Dockerfile instructions include FROM, RUN,
CMD, LABEL, EXPOSE, ENV, ADD, COPY, ENTRYPOINT, VOLUME, USER, WORKDIR, ARG,
HEALTHCHECK and SHELL. Parser directives, continuations and heredocs are rejected.
Advanced `--build-arg`, `--target` and `--no-cache` controls are not implemented.

Context ignore rules exclude `.atlas`. Build-context symlinks are rejected; inspect
what is uploaded and keep secrets out of the context and image layers.

## Inspect and clean up

```text
image candidates
image cleanup training
image delete training
```

Cleanup reserves eligible revisions against new submissions. Active/current or
checkpoint-pinned revisions are protected. Image deletion requires no workspaces
or active jobs. A rejected candidate may already occupy registry storage; cleanup
is best-effort and deleting metadata does not prove physical layer reclamation.
See [security](security.md) and [build troubleshooting](limitations.md).
