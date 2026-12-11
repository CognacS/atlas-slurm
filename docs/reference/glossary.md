# Glossary

| Term | Meaning |
| --- | --- |
| Project | An Atlas/DigitalHub Core project containing images, workspaces, job records and artifact storage. |
| Image | A named built software environment. Each revision records an immutable registry image. `atlas-default` is the automatically prepared host environment. |
| Workspace | Mutable files belonging to an image within a project. A host and its compute jobs can share it live; the artifact-only backend restores separate saved copies. |
| Home | The account's persistent user directory inside a workspace. Atlas credentials and control files use a separate private container directory. |
| Login host | An optional owned CPU service for SSH, editing shared files and submitting independent compute jobs. |
| Interactive allocation | A compute job started through `salloc` or `srun --pty`, with resources, SSH access and a deadline. |
| Batch step | A sequential single-task `srun` command executed within its existing batch allocation. |
| Volume owner | The suspended workflow retaining a session's shared volume after the login host stops. Ending it can remove the volume. |
| Backup | A saved workspace file tree in artifact storage. A complete capture has no known omissions but is not necessarily an application-consistent checkpoint. |
| Recovery checkpoint | A retained complete backup selected to reconstruct files on replacement storage. Recovery does not resume process memory or resubmit workloads. |
| Conflict | Incompatible concurrent changes in the artifact-only backend. Alternatives are retained until explicitly resolved. Live shared writes follow ordinary filesystem rules. |
| Partition | The displayed Atlas queue-policy/GPU-model combination. GPU multiplicity is a separate resource request; displayed partitions do not yet enable submission `--partition`. |
| Available GPUs | The minimum of remaining queue allowance and observed unallocated GPU units for that model. It is an estimate, not a reservation. |
| `@last` | Your latest CLI-recorded submission in the selected project, including ended jobs. |
| `@lastint` | Your latest CLI-recorded interactive submission in that project. |
