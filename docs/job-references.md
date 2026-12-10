# Short job references

`squeue` shows the first **five characters** of each job UID by default. When
visible jobs collide, it shows enough additional characters to distinguish them.
The check includes native Atlas aliases of the visible jobs. IDs are never table
row numbers and do not change when the table is sorted.

```bash
atlas squeue                 # Short IDs
atlas squeue --full-ids      # Full UIDs
atlas squeue --json          # Full IDs in the existing machine-readable schema
```

A unique prefix of at least five hexadecimal characters can be used wherever a
job reference is accepted:

```bash
atlas squeue -j abcde
atlas sacct -j abcde
atlas sstat -j abcde
atlas scontrol show job abcde
atlas scancel abcde
atlas job connect abcde --ssh-config
```

On the login host, Slurm commands are also available without the `atlas` prefix.
Explicit file-log `--job` references accept prefixes too. Full CLI UIDs and native
Atlas UIDs remain valid. Submission receipts, saved records, SSH aliases and JSON
keep full IDs; shortening is a human `squeue` display choice only.

## Ambiguity and scope

An ambiguous prefix is rejected with the matching IDs. Add characters or restrict
the project with `--project`; the CLI never chooses the first match. CLI/native
aliases of the same job count as one candidate. Prefixes are case-insensitive.

Queue uniqueness concerns the current filtered queue. History commands can also
match completed jobs, so an ID shown with five characters in `squeue` may need
more characters for a later historical lookup or cancellation. In particular,
cancellation never silently prefers a running job over a matching archived job.
A reference is not a permanent replacement for its full UID: save full IDs in
scripts and records that must identify a job over time.

Cancellation retains all ownership and infrastructure protections. Visible
monitoring-only jobs participate in collision checks but monitoring never grants
cancellation permission. If project/network failures prevent establishing a
unique destructive reference, use a full UID. Permission-denied projects are
outside the actionable Core scope. No additional confirmation prompt or mapping
service is introduced.

## Your last submission

Use `@last` for the most recently recorded job submitted through this CLI by your
account in the selected project. It works across your laptop and host because it
uses shared project history, not local command history or queue row ordering.
An explicit `--project` selects another project.

```bash
atlas squeue -j '@last'
atlas sacct -j '@last'
atlas sstat -j '@last'
atlas scontrol show job '@last'
atlas scancel '@last'
atlas job connect '@last' --ssh-config
```

Every job-reference argument accepts `@last`, including comma-separated `-j`
lists, multiple `scancel` operands, and all file `--job` options. This applies to
local commands, the interactive `atlas` prompt, and bare Slurm commands on the
host. `atlas job connect @last --ssh-config` installs the fixed project-specific
SSH alias `atlas-PROJECT-last`. OpenSSH resolves the job through the CLI when you
connect; use this alias rather than writing `ssh @last`.

Quotes are optional in
Bash; use quotes in PowerShell to avoid its argument-splatting syntax.

The reference resolves once per command. It includes finished or cancelled jobs
and is not replaced with an older running job. Consequently, `squeue -j @last`
can be empty when that job has finished; `sacct -j @last` shows its history.
`job connect @last` still requires that exact job to be a live interactive
allocation. Adding `--ssh-config` instead registers the dynamic SSH alias and
defers that check until connection time. Infrastructure, other users' submissions and native jobs submitted
outside this CLI do not become your `@last`.

If there is no recorded owned submission, no project is selected, or the latest
submission time is ambiguous, the command fails clearly rather than guessing.
Ownership, cancellation and infrastructure protections remain unchanged.
