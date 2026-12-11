# Inspect GPU capacity with sinfo

Local examples use the Atlas prompt; in a normal laptop terminal, prefix them
with `atlas`. Remote Slurm commands run directly in SSH.

Run `atlas login` once before using monitoring, then:

```sh
sinfo
sinfo --type a40
sinfo --json
```

The default view has one row per available Atlas queue-policy/GPU-model combination. GPU multiplicity does not create extra rows: requesting one or several GPUs is a separate submission concern. Profiles come from the SDK, quotas from your authenticated tenant datasource, and inventory from the authenticated global datasource. No cluster GPU counts, quota values, tenant/queue names or datasource UIDs are hardcoded.

```text
PARTITION          AVAIL  TIMELIMIT  AVAILABLE  QUOTA  GPU-IDLE  GPU-TOTAL
reserved-a40       up     N/A        0          1/1    3         8
shared-a40         up     N/A        3          0/8    3         8
shared-l40s        up     N/A        1          7/8    7         18
```

These numbers illustrate the columns; they are not defaults or guaranteed capacity.

| Column | Meaning |
| --- | --- |
| PARTITION | Reserved/shared policy plus the GPU flavor, grouping the actual supported profiles. |
| AVAIL | Atlas-specific monitoring reachability: up when fresh valid quota and GPU data are available for this partition; otherwise N/A. This does not establish that the queue accepts submissions. Zero free capacity can still be up. |
| TIMELIMIT | Current partition-wide maximum job duration. Currently N/A; historical per-job deadlines are not substituted and N/A does not mean unlimited. |
| AVAILABLE | `min(total queue allowance - committed quota, GPU-IDLE)`. Unknown operands produce N/A. |
| QUOTA | Committed GPU quota / configured allowance for your tenant, this queue and this GPU flavor. The allowance is nominal quota plus the finite borrowing limit. |
| GPU-IDLE | Observed unallocated GPU resource units across the cluster for that model. |
| GPU-TOTAL | Cluster-wide scheduler-reported allocatable GPU resource units, including allocated units. |

Committed quota includes reservations held while final admission is pending. Ordinary queued jobs without a reservation are not counted. Admitted usage is kept separately in JSON and is not added to reservations. Shared allowance is a borrowing ceiling, not owned hardware or guaranteed immediately lendable capacity. GPU utilization is not used to determine allocation.

## Reading the numbers

Reserved/shared rows for the same model overlap the same hardware; do not sum their GPU-IDLE or GPU-TOTAL columns. AVAILABLE is an aggregate estimate, not a reservation or guarantee that a multi-GPU workload fits one node. CPU, memory, node health, other resource constraints and scheduler/cohort policies can prevent admission. Shared jobs remain preemptible.

The deployed metrics support the same allocation model as the dashboard: allocatable units minus GPU requests of assigned Running/Pending pods. Scrape replicas are deduplicated. The exposed dataset lacks complete node readiness/cordon, effective init/sidecar request and physical-device-sharing information. These limitations are included in structured output; do not interpret the count as a complete physical inventory or health guarantee.

The adapter matches only the verified Atlas convention of returned profile IDs `<count>x<flavor>[-shared]`, checks their declared GPU counts, and corroborates flavors against live metric labels when available. If both monitoring sources are unavailable, profile-derived row names remain but capacity is unknown. It does not construct guessed profile identifiers. It discovers the returned reserved/shared queue pair rather than storing tenant queue names; ambiguous layouts yield unknown quota with a diagnostic. Display partition names do not yet enable `--partition` for submission.

## Freshness and failures

The default maximum source sample age is **120 seconds**, a CLI freshness policy rather than an Atlas scheduler limit. Override it explicitly when needed:

```sh
sinfo --max-age 60
```

Queries use one evaluation time. The CLI checks underlying sample ages, rather than treating the query's evaluation timestamp as the scrape time. Quota families are checked separately to avoid timestamp-function label collisions. GPU metric coverage is checked before interpreting an empty allocation vector as zero usage. Responses from a different query evaluation time are rejected, even when a cached age value is small.

Missing, stale, conflicting, non-finite, negative or inconsistent capacity values become N/A, with warnings on stderr. A reported commitment greater than its limit is flagged and does not produce negative AVAILABLE or a silently clamped zero. A missing/unbounded borrowing limit is not converted into a fabricated finite allowance. Authentication errors direct you to login rather than appearing as zero capacity; session renewal uses the existing login manager. A temporarily failed GPU query can leave valid quota visible, and vice versa.

## Structured output and the previous SDK view

`--json` returns an object with `partitions`, observation time, tenant/source scope, sample ages, warnings, limitations and the returned SDK capabilities. Unknown numbers are JSON null. Each row also includes numeric `quota_used`, `quota_total`, separate `admitted_usage`, the backend queue and actual matching profile IDs. `--json` works before or after sinfo; stdout remains JSON and diagnostics remain inside the object.

```sh
sinfo --capabilities
sinfo --type cpu
```

These preserve the previous SDK-only capability/instance-usage view, including its JSON-style presentation, without requiring Grafana. Capability limits and instance utilization are not free inventory. `--type gpu` displays all GPU partitions; `--type MODEL` filters by flavor, case-insensitively. An empty filtered table retains its column header.

For data/authentication risks, see the [security guide](../security.md). For remaining backend gaps, see [limitations](../limitations.md).

## Table sorting

Use `-S/--sort` and the command-specific Slurm environment default to order rows. Numeric values sort numerically; unknowns remain last. Readable column names support Atlas-specific GPU/quota fields. JSON ignores table sorting. See [sorting options and defaults](../table-sorting.md).

## Automatic submission selection

For GPU requests, submission reuses this verified capacity query once and ranks
compatible profiles by sufficient AVAILABLE units, then greater AVAILABLE, then
configured preferences and profile ID. Profiles must still satisfy the exact GPU
count, CPU/memory constraints and any verified requested GPU type. AVAILABLE
includes committed quota reservations and global idle inventory; it is an
aggregate observation, not a reservation or proof of placement on one node.

Missing counts remain unknown. Known zero capacity can still be submitted to the
Atlas queue. When monitoring cannot be queried, submission prints a short warning
and uses the configured deterministic order, without opening a login browser.
An explicit GPU type still requires a verified live or project mapping. CPU-only
submission does not query monitoring. The recorded job includes the selected
profile, observed timestamp, headroom and selection basis for later inspection.
