# Live verification — 10 December 2026

The CPU-only host and recovery cycle passed within the approved 30-minute window.
The existing user host and workspace were not restarted or used for test data.

## Verified behavior

- Built and probed the CUDA 13.2.1 / Ubuntu 24.04 host image.
- Started a reserved CPU host with a 3 GiB workflow-held RWX volume and the shared
  default Python environment. No GPU was allocated.
- Uploaded and installed a small offline wheel in that environment. A separate
  CPU job imported it and read the host's file from the same live workspace.
- Saved a complete artifact checkpoint with the recorded immutable image and
  verified that sync logs were present.
- Stopped the host, confirmed its native termination and released its volume.
- Selected the final shutdown checkpoint, created a different volume, and restored
  the file and installed package. The recorded image reference was retained.
- Verified that recovery did not resubmit workloads. A separate read-only observer
  compared full job IDs before and after recovery.

The final cycle used project `slurm-check-3383e498bf57`. The original volume was
`v-053cbe1eeda049bc95a02018e172105c-workspace`; recovery used
`v-23298d5064c54ce8a0ddcd443e1d1355-workspace`.
The test job was `40a3ab48234c4ffbb1a80f737b141d84`.

## Fixes and workflow clarification

The first provisioning attempt exposed a missing Hera build-output callback:
Core reported `workflowSpec is null`. The CLI now submits its fixed suspend
workflow through Core's compiled-workflow field. This removes an unnecessary
Python build job and retains an allocation-free volume owner. Regression tests
check the compiled specification and project/run/ReadWriteMany ownership gates.

The host image also ensures that a base image's existing UID-1000 account can use
SSH keys even if its password entry was locked. Password and keyboard-interactive
SSH authentication remain disabled.

Shutdown performs a final save. That save may supersede the latest checkpoint ID;
list and choose retained checkpoints **after** shutdown when preparing recovery.
The earlier test's superseded ID was correctly rejected. The corrected cycle
selected the retained final checkpoint and passed.

## Cleanup and limits

Both test hosts and their volume owners were confirmed stopped. The disposable
project and its image registrations were deleted. A separate S3 cleanup removed
2,056 test-prefix objects and confirmed that no current objects remained. Generated
test SSH aliases, identities and state directories were removed.

Core does not prove physical registry-layer garbage collection. S3 bucket-versioning
status was not accessible, so hidden historical object versions were not verified.
No cluster administrators or permission changes were used.

All 734 local regression tests passed after the provisioning fix, along with lint
and formatting checks. This was a CPU-only test; GPU execution with the new image
was not part of this approval. Independent Gemini review remains unavailable due
to the previously reported integration failure; no provider retry was made.
