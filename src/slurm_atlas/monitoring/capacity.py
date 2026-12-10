"""Atlas partition capacity: tenant queue commitments plus shared GPU inventory.

Counts are observations, not bookings. This adapter implements the verified Atlas
profile/queue conventions and fails closed on ambiguous or incomplete metrics.
"""

from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import re
import time

import requests

from slurm_atlas.monitoring.auth import monitoring_session
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import (
    LoginRequired,
    discover_sources,
    instant_vector,
)

# Client freshness policy, not a cluster capacity or scheduler configuration.
DEFAULT_MAX_AGE = 120
GPU_RESOURCE = "nvidia_com_gpu"
GLOBAL_FAMILIES = {
    "kube_node_status_allocatable",
    "kube_node_spec_taint",
    "kube_pod_container_resource_requests",
    "kube_pod_status_phase",
}
QUOTA_PREFIX = "kueue_cluster_queue_"


def count(value):
    """GPU resource units must be finite, nonnegative integers."""
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return (
        int(number)
        if math.isfinite(number) and number >= 0 and number.is_integer()
        else None
    )


def unique_count(values):
    """Equal replicas are one observation; conflicting replicas are unknown."""
    values = list(values)
    if not values:
        return None
    parsed = [count(v) for v in values]
    return parsed[0] if parsed[0] is not None and len(set(parsed)) == 1 else None


def profiles_by_partition(profiles):
    """Match returned Atlas IDs; never construct or submit a guessed profile ID.

    Atlas's verified convention is <count>x<flavor>[-shared]. Cross-check the
    count against the declared GPU resource and later the live flavor labels.
    """
    partitions = defaultdict(list)
    for profile in profiles:
        match = re.fullmatch(r"(\d+)x(.+?)(-shared)?", profile["id"])
        resources = profile.get("resources") or {}
        limits = resources.get("limits") or {}
        requested = resources.get("requests") or {}
        declared = count(
            limits.get("nvidia.com/gpu", requested.get("nvidia.com/gpu", 0))
        )
        if match and declared and int(match[1]) == declared:
            partitions[("shared" if match[3] else "reserved", match[2])].append(
                profile["id"]
            )
    return partitions


def quota_by_queue(samples, namespace):
    """Keep the tenant/queue/flavor boundary and authoritative replica role."""
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for sample in samples:
        labels = sample["metric"]
        if (
            labels.get("namespace") != namespace
            or labels.get("resource") != "nvidia.com/gpu"
        ):
            continue
        role = labels.get("replica_role")
        if role not in ("leader", "standalone"):
            continue
        if not all(
            isinstance(labels.get(key), str) and labels[key]
            for key in ("cluster_queue", "flavor", "__name__")
        ):
            continue
        key = (labels["cluster_queue"], labels["flavor"])
        groups[key][role][labels["__name__"].removeprefix(QUOTA_PREFIX)].append(
            sample["value"][1]
        )
    result = {}
    for key, roles in groups.items():
        metrics = roles.get("leader", roles.get("standalone"))
        result[key] = {name: unique_count(values) for name, values in metrics.items()}
    return result


def queue_names(quotas):
    """Discover the observed reserved/<same-name>-shared queue pair."""
    names = {queue for queue, _ in quotas}
    pairs = [name for name in names if name + "-shared" in names]
    if len(pairs) == 1 and len(names) == 2:
        return {"reserved": pairs[0], "shared": pairs[0] + "-shared"}
    # A tenant may expose only one queue. Its verified policy must be explicit.
    if len(names) == 1:
        name = next(iter(names))
        return {"shared" if name.endswith("-shared") else "reserved": name}
    return {}


def gpu_inventory(inventory, models, allocations):
    """Deduplicate node counters and map the actual model taint, not utilization."""
    capacity = defaultdict(list)
    flavors = defaultdict(set)
    assigned = defaultdict(list)
    for sample in inventory:
        capacity[sample["metric"]["node"]].append(sample["value"][1])
    for sample in models:
        labels = sample["metric"]
        if (
            labels.get("key") == "nvidia.com/gpu.model"
            and count(sample["value"][1]) == 1
        ):
            flavors[labels["node"]].add(labels["value"])
    for sample in allocations:
        node = sample["metric"].get("node")
        if node:  # Pending pods without an assigned node hold no node inventory.
            assigned[node].append(sample["value"][1])
    if not capacity or any(
        node not in capacity and unique_count(values) != 0
        for node, values in assigned.items()
    ):
        return None
    totals = defaultdict(lambda: {"total": 0, "idle": 0})
    for node, values in capacity.items():
        total = unique_count(values)
        if total is None:
            return None
        if total == 0:
            continue
        if len(flavors[node]) != 1:
            return None  # An unmapped node could belong to any displayed model.
        used = unique_count(assigned[node]) if node in assigned else 0
        if used is None or used > total:
            return None
        group = totals[next(iter(flavors[node]))]
        group["total"] += total
        group["idle"] += total - used
    return dict(totals)


class Observation:
    """One query time, bounded freshness and safe partial-failure diagnostics."""

    def __init__(self, client, when, max_age):
        self.client, self.when, self.max_age = client, when, max_age
        self.warnings = []
        self.ages = {}

    def query(self, source, name, expression):
        try:
            rows = instant_vector(self.client, source, expression, self.when)
            for row in rows:
                if not isinstance(row["metric"], dict) or len(row["value"]) != 2:
                    raise ValueError("Invalid metric shape")
                float(row["value"][1])
                # Reject cached responses from a different evaluation time,
                # even if their cached age value looked fresh when computed.
                if abs(float(row["value"][0]) - self.when) > 1:
                    raise ValueError("Monitoring evaluation time mismatch")
            return rows
        except LoginRequired:
            raise  # Authentication failure must direct the user to login.
        except (AtlasError, requests.RequestException, ValueError, KeyError, TypeError):
            self.warnings.append(name + " query unavailable")
            return None

    def fresh(self, source, name, selector):
        """Timestamp a raw vector selector; processed expressions reset sample time."""
        rows = self.query(
            source, name + " freshness", "time() - min(timestamp(" + selector + "))"
        )
        age = float(rows[0]["value"][1]) if rows and len(rows) == 1 else math.inf
        self.ages[name] = age if math.isfinite(age) else None
        if not math.isfinite(age) or age < 0 or age > self.max_age:
            self.warnings.append(
                name + " metrics are missing, stale or clock-inconsistent"
            )
            return False
        return True


def partition_info(args, core, choices, *, profiles=None):
    """Return table rows and provenance; no projects, jobs or volumes are changed."""
    max_age = getattr(args, "max_age", DEFAULT_MAX_AGE)
    if not math.isfinite(max_age) or max_age <= 0:
        raise AtlasError("--max-age must be positive and finite")
    profiles = core.profiles() if profiles is None else profiles
    partitions = profiles_by_partition(profiles)
    with monitoring_session(core) as (client, identity):
        tenant_source, global_source = discover_sources(client)
        when = time.time()
        observation = Observation(client, when, max_age)
        mapped = {profile for ids in partitions.values() for profile in ids}
        if any(
            count(
                ((p.get("resources") or {}).get("limits") or {}).get(
                    "nvidia.com/gpu", 0
                )
            )
            and p["id"] not in mapped
            for p in profiles
        ):
            observation.warnings.append(
                "Some GPU profiles do not match the verified Atlas convention; inspect --capabilities"
            )
        namespace = json.dumps(identity["tenant"])
        quota_selector = (
            '{__name__=~"kueue_cluster_queue_(nominal_quota|borrowing_limit|resource_reservation|resource_usage)",namespace='
            + namespace
            + ',resource="nvidia.com/gpu"}'
        )
        quota_rows = observation.query(tenant_source, "quota", quota_selector)
        # timestamp() drops the metric name. Check families separately so
        # equal queue/flavor labels from different counters cannot collide.
        quota_fresh = all(
            [
                observation.fresh(
                    tenant_source,
                    "quota " + name,
                    QUOTA_PREFIX
                    + name
                    + "{namespace="
                    + namespace
                    + ',resource="nvidia.com/gpu"}',
                )
                for name in ("nominal_quota", "borrowing_limit", "resource_reservation")
            ]
        )
        quotas = (
            quota_by_queue(quota_rows or [], identity["tenant"]) if quota_fresh else {}
        )
        queues = queue_names(quotas)
        if not queues:
            observation.warnings.append("Tenant queue mapping unavailable or ambiguous")
        inventory = observation.query(
            global_source,
            "GPU inventory",
            'kube_node_status_allocatable{resource="' + GPU_RESOURCE + '"}',
        )
        models = observation.query(
            global_source,
            "GPU models",
            'kube_node_spec_taint{key="nvidia.com/gpu.model"}',
        )
        # Scrape replicas must not multiply a container's reservation. Include
        # assigned Pending/Running pods; ignore unbound pending pods below.
        allocations = observation.query(
            global_source,
            "GPU allocation",
            'sum by(node) (max by(namespace,pod,node,container)(kube_pod_container_resource_requests{resource="'
            + GPU_RESOURCE
            + '"}) * on(namespace,pod) group_left() max by(namespace,pod)(kube_pod_status_phase{phase=~"Running|Pending"} == 1))',
        )
        family_selector = '{__name__=~"' + "|".join(sorted(GLOBAL_FAMILIES)) + '"}'
        families = observation.query(
            global_source,
            "GPU metric coverage",
            "count by(__name__)(" + family_selector + ")",
        )
        covered = {row["metric"].get("__name__") for row in families or []}
        global_fresh = observation.fresh(
            global_source, "GPU inventory/allocation", family_selector
        )
        gpu = None
        if (
            GLOBAL_FAMILIES <= covered
            and global_fresh
            and inventory is not None
            and models is not None
            and allocations is not None
        ):
            gpu = gpu_inventory(inventory, models, allocations)
        if gpu is None:
            observation.warnings.append(
                "GPU counts unavailable: incomplete, conflicting or stale inventory/allocation"
            )
        live_flavors = {flavor for _, flavor in quotas} | set(gpu or {})
        rows = []
        for (policy, flavor), profile_ids in sorted(partitions.items()):
            if args.type and args.type.lower() not in ("gpu", flavor.lower()):
                continue
            if live_flavors and flavor not in live_flavors:
                observation.warnings.append(
                    "Unverified GPU flavor for returned profiles: " + flavor
                )
                continue
            quota = quotas.get((queues.get(policy), flavor), {})
            nominal, borrowing = (
                quota.get("nominal_quota"),
                quota.get("borrowing_limit"),
            )
            total = (
                nominal + borrowing
                if nominal is not None and borrowing is not None
                else None
            )
            used = quota.get("resource_reservation")
            consistent = total is not None and used is not None and used <= total
            if total is not None and used is not None and used > total:
                observation.warnings.append(
                    policy + "-" + flavor + ": committed quota exceeds reported limit"
                )
            elif not consistent:
                observation.warnings.append(
                    policy + "-" + flavor + ": quota limit or commitment unavailable"
                )
            hardware = (gpu or {}).get(flavor, {})
            idle = hardware.get("idle")
            rows.append(
                {
                    "partition": policy + "-" + flavor,
                    # Atlas-specific reachability: zero headroom still counts
                    # as up when this partition has fresh, valid observations.
                    "avail": "up" if consistent and idle is not None else None,
                    "timelimit": None,
                    "available": min(total - used, idle)
                    if consistent and idle is not None
                    else None,
                    "quota": str(used) + "/" + str(total) if consistent else None,
                    "gpu_idle": idle,
                    "gpu_total": hardware.get("total"),
                    "quota_used": used,
                    "quota_total": total,
                    "admitted_usage": quota.get("resource_usage"),
                    "queue": queues.get(policy),
                    "gpu_type": flavor,
                    "profiles": sorted(profile_ids),
                }
            )
        return {
            "partitions": rows,
            "scope": "tenant queue quota; cluster-wide GPU inventory",
            "tenant": identity["tenant"],
            "sources": {"quota": tenant_source, "gpu_inventory": global_source},
            "observed_at": datetime.fromtimestamp(when, timezone.utc).isoformat(),
            "quota_basis": "committed reservations",
            "availability_basis": "fresh valid monitoring data",
            "sample_age_seconds": observation.ages,
            "max_age_seconds": max_age,
            "warnings": sorted(set(observation.warnings)),
            "limitations": [
                "AVAIL reports fresh valid monitoring, not queue-open policy; native partition-wide time limits remain unknown.",
                "GPU counts follow dashboard allocation accounting; node health, init/sidecar effects and physical sharing are not fully exposed.",
                "Shared rows repeat overlapping hardware; AVAILABLE is an aggregate estimate, not guaranteed single-node admission.",
            ],
            "capabilities": profiles,
        }
