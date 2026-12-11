# Documentation

Start with [Getting started](getting-started.md) for the shortest path from
installation to a GPU job.

Local examples run at the Atlas prompt opened with `atlas`. In a normal laptop
terminal, use `atlas <command>`. In remote SSH terminals, run Linux and Slurm
commands directly.

## Guides

| Task | Guide |
| --- | --- |
| Install, update or remove Atlas | [Installation](guides/installation.md) |
| Log in and inspect saved sessions | [Authentication](guides/authentication.md) |
| Start a host and connect through SSH | [Remote host](guides/remote-host.md) |
| Work in a GPU allocation or connect an IDE | [Interactive jobs](guides/interactive-jobs.md) |
| Upload or download files and directories | [File transfers](guides/file-transfers.md) |
| Save backups and recover files | [Backups and recovery](guides/backups-and-recovery.md) |
| Edit commands and recall history | [Interactive shell](guides/interactive-shell.md) |

## Reference

- [Commands](reference/commands/README.md) and [resource options](reference/resource-options.md)
- [Job references](reference/job-references.md), [sorting](reference/table-sorting.md) and [permission caching](reference/permission-cache.md)
- [Images](reference/images.md), [workspaces](reference/workspaces.md) and [shared storage](reference/shared-storage.md)
- [Local and remote interfaces](reference/modes.md), [SSH integration](reference/ssh.md) and [job time limits](reference/time-limits.md)
- [Monitoring sessions](reference/monitoring.md), [security](reference/security.md) and [limitations](reference/limitations.md)
- [Glossary](reference/glossary.md)
- [Deprecated file utilities](reference/file-navigation.md)

## Development

- [Source layout](development/package-layout.md)
- [Runner lifecycle](development/runner-lifecycle.md)
- [Testing and package builds](development/testing.md)
- [Roadmap](development/roadmap.md)

See the [examples](../examples/README.md) for Dockerfiles and batch scripts,
and the [changelog](../CHANGELOG.md) for release information.
