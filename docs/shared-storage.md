> Self-service alternative: `atlas host start ... --session-volume SIZE` uses a
> workflow-held RWX filesystem with periodic S3 backups. Its lifetime is bounded
> by the owner workflow and native allocation limits. See [remote host](remote-host.md).
> The independent-storage requirements below apply to the `--claim` route.

# Shared storage, host recovery and artifact backups

The workspace filesystem belongs to the project, independently of any host or
compute job. One project CephFS/RWX claim contains `workspaces/<workspace-id>`
directories. Host and compute jobs mount the existing claim through the SDK's
`shared_volume` interface. Stopping a host never deletes the claim or workspace.

## S3 and the live filesystem

For the test project, `s3://dkm-datalake/slurm-atlas-gpu-test-854bd990/` is the project
datalake. The CLI already uses the SDK's artifact/S3 configuration there, including
its reserved state artifact. No new bucket or credentials are required for backups.
That bucket path is not a mounted POSIX filesystem or a Kubernetes claim name.

The independently managed CephFS claim supplies live cross-node file access. S3
stores recovery checkpoints of changed content. Compute jobs neither restore nor
publish private artifact trees while using the shared backend. One host serializes
artifact publication for its workspace, so there is no per-job artifact conflict
merge. Concurrent writes on the volume follow ordinary filesystem semantics.

## Provision once

This account has not established a supported authorized route for provisioning
and labeling an independent RWX claim. The SDK can attach an existing claim. No
suitable claim appeared in the 33 accessible test-project run records inspected;
that is historical run evidence, not an authoritative inventory.

Give the operator [the PVC template](../examples/storage/project-pvc.yaml) and ask for:

* A CephFS-backed, Bound, filesystem-mode **ReadWriteMany** claim in the actual Atlas
  execution namespace, labeled `dhcore/project=slurm-atlas-gpu-test-854bd990` for this
  test project (use the corresponding label for another project).
* No host/job/workflow owner reference and no cleanup rule that removes the claim
  when those resources end. A workflow-generated temporary claim is unsuitable.
* Approved capacity, quota/expansion rules, retention and backup guarantees.
  The template deliberately supplies no guessed capacity or storage-class name.
* Access compatible with UID/GID 1000 used by the supplied server/compute images.
  Custom images must use compatible Unix identities and permissions.
* Prefer `Retain` on the bound PV as an accidental-deletion safeguard. The separate
  [merge patch](../examples/storage/pv-retain.patch.yaml) is for an operator, not the
  CLI. If the PVC is deleted, retained underlying storage requires operator recovery;
  it is not automatically remountable through the deleted claim.

These files are templates, not an instruction to grant the CLI administrator
access. Nothing is applied automatically. Operators should confirm the namespace,
CephFS class and permissions rather than copy guessed cluster settings.

## Register and use

After selecting the project with `atlas init`, register the provided claim:

```console
atlas storage use ACTUAL_CLAIM_NAME
atlas storage show
atlas host start login --server-image remote-login
atlas host status login
atlas host connect login
```

Registration changes remote project metadata, not `.atlas` or Kubernetes resources.
It is a default for future workspace bindings. Existing workspaces retain their
recorded claim; `--claim` is an explicit host-start override and cannot silently
rebind an existing shared workspace to a different claim. Runtime startup verifies
Bound/RWX/non-disposable ownership and the actual mount before enabling submissions.
The runtime cannot infer an operator's retention guarantees or the PV reclaim policy.

On first initialization, the host restores the saved artifact head into a temporary
directory on the volume and publishes the workspace directory only after a complete
restore. A failed restore does not expose a partial initialized workspace. Hard-kill
leftovers may leave hidden `.atlas-restore-*` staging directories for operator cleanup.

On recovery, an existing matching workspace marker means **the volume is authoritative**:
no older artifact snapshot is copied over newer volume files. A missing root while
compute jobs remain causes an error rather than quietly recreating their workspace.
Never erase an identity marker to force initialization over unknown files.

## Checkpoints

The host runs one background uploader per workspace, by default every five minutes.
It reuses the existing hashing, immutable content storage and conditional catalogue
publication. Only changed contents are uploaded; deletions are recorded, and
unchanged files reuse saved blobs. `.atlas-workspace-id` is internal metadata and
is never part of a recoverable user snapshot. Failed uploads leave the previous
confirmed artifact head and live volume intact.

```console
atlas host backup login
atlas host status login
atlas file snapshots list
atlas file snapshots configure --save-interval 300
atlas file snapshots configure --versions 4 --interval 86400
atlas file snapshots cleanup --keep 1
```

`backup` acknowledges a request, not completion. Status exposes SAVING, SAVED,
PARTIAL or FAILED, last confirmed head/times and changing-file count. PARTIAL means
some actively changing files could not be captured and remain for retry; it is not
a complete shutdown checkpoint. Configuration changes take effect on subsequent
backup cycles; an explicit backup request wakes the uploader. The history default
is current plus three archives with a job/host-driven daily threshold, not per-job
workspace versions. Cleanup protects active writer/current/history references.

A live scan is not an application transaction or a storage-level snapshot. Training
code must flush/finish its checkpoint files (preferably using atomic rename). RAM
buffers that never reached the filesystem cannot be recovered after a crash.

## Stop and recover

```console
atlas host stop login
atlas host status login
atlas host stop login --force
```

Normal stop records DRAINING and blocks new managed submissions atomically. The host
waits for its workspace's existing compute jobs to finish and requests a complete
checkpoint. A failed/partial backup keeps it draining and retries on subsequent
cycles; inspect status or explicitly force-stop if necessary. After a successful
checkpoint, the host requests native service termination. SSH disconnect alone
never requests host shutdown.

Forced stop, host failure or native termination can interrupt an artifact upload.
The claim and its data are retained and independent compute jobs are not cancelled.
After confirming native termination with `host status`, start a replacement host
with the same compute image/workspace. It remounts existing live files and resumes
checkpointing. It can start while independent compute jobs continue running.

## Cleanup and remaining limits

The CLI does not delete the project claim, automatically or on host stop. Shared
workspace copy/move/delete and in-place artifact snapshot restore remain disabled;
normal host file tools operate on live contents. Metadata snapshot list/configure/
cleanup are supported, and cannot modify live file contents.

Destructive project storage cleanup is an explicit operator operation, after all
writers have stopped and a quiescent backup has been verified. A completed scan
while editors/jobs are writing is not sufficient proof that the volume is safe to
delete. Whole-volume destruction must account for every workspace on the project
claim, not only the last host's workspace.

Storage-system failure or deliberate claim deletion is different from host failure.
If the live filesystem is unavailable, recovery from artifacts is limited to the
last successfully captured data. Full deployed host-death/remount and cross-node
retention tests remain blocked until an independent claim is provided. Local
recovery tests and the live S3 checkpoint/restore test do not establish that volume
lifetime guarantee.

Reference: [SDK shared volumes](https://scc-digitalhub.github.io/docs/0.16/sdk/reference/configuration/kubernetes/)
and [Kubernetes PV retention](https://kubernetes.io/docs/concepts/storage/persistent-volumes/).
