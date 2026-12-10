"""Read unit-scoped pod observations without exposing any additional Core rights."""

from collections import defaultdict
import json
import time

import requests

from slurm_atlas.monitoring.auth import monitoring_session
from slurm_atlas.monitoring.capacity import DEFAULT_MAX_AGE, Observation, unique_count
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import discover_sources
from slurm_atlas.jobs.queue import owner_display, profile_map
from slurm_atlas.jobs.resources import numeric_quantity


LABEL_KEYS = (
    "dhcore_run",
    "dhcore_project",
    "dhcore_user",
    "dhcore_template",
    "dhcore_framework",
    "kueue_x_k8s_io_queue_name",
)


def pod_observations(labels, phases, resources, profiles, namespace):
    """Deduplicate scrape replicas before counting containers or listing jobs."""
    label_sets = defaultdict(set)
    phase_sets = defaultdict(set)
    containers = defaultdict(list)
    for row in labels:
        m = row["metric"]
        if m.get("namespace") == namespace and m.get("pod"):
            label_sets[m["pod"]].add(tuple(m.get(k) for k in LABEL_KEYS))
    for row in phases:
        m = row["metric"]
        if m.get("namespace") == namespace and unique_count([row["value"][1]]) == 1:
            phase_sets[m["pod"]].add(m["phase"])
    for row in resources:
        m = row["metric"]
        if m.get("namespace") == namespace and m.get("resource") == "nvidia_com_gpu":
            containers[(m["pod"], m.get("container", ""), m.get("node", ""))].append(
                row["value"][1]
            )
    by_pod = defaultdict(list)
    container_nodes = defaultdict(set)
    for pod, container, node in containers:
        container_nodes[(pod, container)].add(node)
    for (pod, container, node), values in containers.items():
        # A pod/container cannot be assigned to two nodes. A scrape race must
        # not double its GPU reservation or produce a synthetic allocation.
        value = (
            unique_count(values)
            if len(container_nodes[(pod, container)]) == 1
            else None
        )
        by_pod[pod].append((value, node))
    partitions = profile_map(profiles)
    result = []
    for pod, values in label_sets.items():
        if len(values) != 1 or len(phase_sets[pod]) != 1:
            continue  # Conflicting replicas are not evidence of a current job.
        phase = next(iter(phase_sets[pod]))
        if phase not in ("Running", "Pending"):
            continue
        m = dict(zip(LABEL_KEYS, next(iter(values))))
        profile = m.get("dhcore_template")
        partition = partitions.get(profile)
        # Cross-check the profile's policy against the actual queue suffix.
        queue = m.get("kueue_x_k8s_io_queue_name")
        if partition and (
            not queue or queue.endswith("-shared") != partition.startswith("shared-")
        ):
            partition = None
        counts = by_pod[pod]
        gpu = (
            sum(n for n, _ in counts)
            if counts and all(n is not None for n, _ in counts)
            else None
        )
        if not counts and profile in ("cpu", "cpu-shared"):
            gpu = 0
        allocated = gpu if counts and all(node for _, node in counts) else 0
        result.append(
            {
                **m,
                "pod": pod,
                "phase": phase,
                "profile": profile,
                "partition": partition,
                "gpus": gpu,
                "allocated_gpus": allocated,
                "nodes": sorted({node for _, node in counts if node}),
            }
        )
    return result


def queue_rows(pods):
    """Separate identified batch runs from unmatched allocated GPU units.

    Residuals are computed before filters, by full owner label and partition.
    They are never inferred from utilization percentages or quota headroom.
    """
    runs = defaultdict(list)
    total = defaultdict(int)
    identified = defaultdict(int)
    projects = defaultdict(set)
    invalid = set()
    for pod in pods:
        owner, partition = pod.get("dhcore_user"), pod.get("partition")
        group = (owner, partition)
        if owner and partition:
            if pod["allocated_gpus"] is None:
                invalid.add(group)
            else:
                total[group] += pod["allocated_gpus"]
            projects[group].add(pod.get("dhcore_project"))
        if pod.get("dhcore_framework") == "k8sjob" and pod.get("dhcore_run"):
            runs[pod["dhcore_run"]].append(pod)
    jobs = []
    for run_id, observations in runs.items():
        # A run can have replacement pods. Aggregate reservations without
        # creating duplicate job rows, but do not guess conflicting identities.
        identity = {
            (p.get("dhcore_user"), p.get("dhcore_project"), p.get("partition"))
            for p in observations
        }
        if len(identity) != 1:
            continue
        pod = observations[0]
        owner, project, partition = next(iter(identity))
        for p in observations:
            if p["allocated_gpus"] is not None:
                identified[(owner, partition)] += p["allocated_gpus"]
        counts = [p["gpus"] for p in observations]
        gpu = sum(counts) if all(n is not None for n in counts) else None
        phase = (
            "Running"
            if any(p["phase"] == "Running" for p in observations)
            else "Pending"
        )
        nodes = sorted({node for p in observations for node in p["nodes"]})
        jobs.append(
            {
                "id": run_id,
                "native_id": run_id,
                "project": project,
                "project_label": project,
                "name": None,
                "owner": None,
                "owner_label": owner,
                "user": owner_display(owner),
                "state": "R" if phase == "Running" else "PD",
                "pod_phase": phase,
                "partition": partition,
                "profile": pod["profile"],
                "gpus": gpu,
                "elapsed_seconds": 0 if phase == "Pending" else None,
                "time": "00:00:00" if phase == "Pending" else None,
                "time_limit": None,
                "nodes": len(nodes) or None,
                "nodelist_reason": ",".join(nodes) or None,
                "pods": [p["pod"] for p in observations],
                "sources": ["monitoring"],
                "synthetic": False,
            }
        )
    unidentified = []
    for (owner, partition), gpu in sorted(total.items()):
        remainder = gpu - identified[(owner, partition)]
        if remainder <= 0 or (owner, partition) in invalid:
            continue
        project_set = projects[(owner, partition)] - {None}
        project = next(iter(project_set)) if len(project_set) == 1 else None
        unidentified.append(
            {
                "id": None,
                "native_id": None,
                "project": project,
                "project_label": project,
                "name": "[unidentified GPU use]",
                "owner": None,
                "owner_label": owner,
                "user": owner_display(owner),
                "partition": partition,
                "state": "UNK",
                "gpus": remainder,
                "time": None,
                "time_limit": None,
                "nodes": None,
                "nodelist_reason": None,
                "sources": ["monitoring"],
                "synthetic": True,
                "explanation": "Allocated GPU units not matched to an identifiable Core batch run; not a verified job or pending state.",
            }
        )
    return jobs, unidentified


def resource_details(samples, pod_names, namespace):
    """Aggregate declared resources once per container; conflicts stay unknown."""
    quantities = defaultdict(list)
    nodes = defaultdict(set)
    containers = set()
    units = {"cpu": "core", "memory": "byte", "nvidia_com_gpu": "integer"}
    for sample in samples:
        m = sample["metric"]
        pod, container, resource = m.get("pod"), m.get("container"), m.get("resource")
        if (
            m.get("namespace") != namespace
            or pod not in pod_names
            or not container
            or resource not in units
        ):
            continue
        containers.add((pod, container))
        if m.get("node"):
            nodes[pod].add(m["node"])
        value = (
            numeric_quantity(sample["value"][1])
            if m.get("unit") == units[resource]
            else None
        )
        if (
            resource == "nvidia_com_gpu"
            and value is not None
            and not value.is_integer()
        ):
            value = None
        quantities[(pod, container, resource)].append(value)
    result = {}
    for resource, field in (
        ("cpu", "cpu"),
        ("memory", "memory"),
        ("nvidia_com_gpu", "gpu"),
    ):
        values = []
        for pod, container in containers:
            observed = quantities.get((pod, container, resource), [])
            value = (
                observed[0]
                if observed
                and None not in observed
                and len(set(observed)) == 1
                and len(nodes[pod]) <= 1
                else None
            )
            values.append(value)
        result[field] = (
            numeric_quantity(str(sum(values)))
            if values and all(v is not None for v in values)
            else None
        )
    known_nodes = sorted({node for values in nodes.values() for node in values})
    if any(len(values) > 1 for values in nodes.values()):
        known_nodes = []
    return result, known_nodes


def observe_queue(core, profiles, when=None, *, details=False):
    """Use the saved authenticated session; never prompt or open a browser."""
    result = {"jobs": [], "unidentified": [], "warnings": []}
    try:
        with monitoring_session(core) as (client, identity):
            source, _ = discover_sources(client)
            namespace = identity["tenant"]
            ns = json.dumps(namespace)
            selectors = {
                "pod labels": "kube_pod_labels{namespace=" + ns + "}",
                "pod phases": "kube_pod_status_phase{namespace=" + ns + "}",
                "GPU requests": "kube_pod_container_resource_requests{namespace="
                + ns
                + ',resource="nvidia_com_gpu"}',
            }
            if details:
                for name, family in (
                    ("GPU requests", "requests"),
                    ("resource limits", "limits"),
                ):
                    selectors[name] = (
                        "kube_pod_container_resource_"
                        + family
                        + "{namespace="
                        + ns
                        + ',resource=~"cpu|memory|nvidia_com_gpu"}'
                    )
            observation = Observation(client, when or time.time(), DEFAULT_MAX_AGE)
            # One vector request carries all three families at the same
            # evaluation time, reducing HTTP round trips without shared threads
            # or stale cached results. Metric names keep the families distinct.
            expressions = list(selectors.values())
            if details:
                # PromQL set union ignores metric names: requests and limits
                # need a distinct family label to survive identical label sets.
                expressions = [
                    "label_replace(" + expr + ',"atlas_family","$1","__name__","(.*)")'
                    for expr in expressions
                ]
            selector = " or ".join(expressions)
            rows = observation.query(source, "unit jobs", selector)
            # timestamp() of the union expression reports evaluation time.
            # Select raw families directly to retain their actual sample ages.
            freshness_selector = (
                "{namespace="
                + ns
                + ',__name__=~"kube_pod_labels|kube_pod_status_phase|kube_pod_container_resource_requests",'
                + 'resource=~"nvidia_com_gpu|"}'
            )
            if details:
                freshness_selector = (
                    "{namespace="
                    + ns
                    + ',__name__=~"kube_pod_labels|kube_pod_status_phase|kube_pod_container_resource_requests",resource=~"cpu|memory|nvidia_com_gpu|"}'
                )
            fresh = observation.fresh(source, "unit job", freshness_selector)
            # timestamp drops metric names. Check the limits family separately,
            # and preserve job identity/requests if limits alone are unavailable.
            limits_fresh = details and observation.fresh(
                source,
                "resource limits",
                "kube_pod_container_resource_limits{namespace="
                + ns
                + ',resource=~"cpu|memory|nvidia_com_gpu"}',
            )
            if fresh and rows is not None:
                families = defaultdict(list)
                for row in rows:
                    families[row["metric"].get("__name__")].append(row)
                pods = pod_observations(
                    families["kube_pod_labels"],
                    families["kube_pod_status_phase"],
                    families["kube_pod_container_resource_requests"],
                    profiles,
                    namespace,
                )
                result["jobs"], result["unidentified"] = queue_rows(pods)
                if details:
                    for job in result["jobs"]:
                        resource_requests, nodes = resource_details(
                            families["kube_pod_container_resource_requests"],
                            job["pods"],
                            namespace,
                        )
                        limits, _ = resource_details(
                            families["kube_pod_container_resource_limits"]
                            if limits_fresh
                            else [],
                            job["pods"],
                            namespace,
                        )
                        job.update(
                            resource_requests=resource_requests, resource_limits=limits
                        )
                        if nodes:
                            job.update(
                                nodes=len(nodes), nodelist_reason=",".join(nodes)
                            )
            result["warnings"] = observation.warnings
            result["sample_age_seconds"] = observation.ages.get("unit job")
            if fresh and limits_fresh:
                result["sample_age_seconds"] = max(
                    observation.ages["unit job"], observation.ages["resource limits"]
                )
    except (
        AtlasError,
        requests.RequestException,
        OSError,
        KeyError,
        ValueError,
        TypeError,
    ):
        # Keep readable Core jobs, but do not silently claim unit completeness.
        # Fixed text prevents credentials/server responses entering diagnostics.
        from slurm_atlas.common.config import remote_interface

        result["warnings"].append(
            "Unit monitoring unavailable on this host; showing readable Core jobs only. On your local computer run: atlas login --host login"
            if remote_interface()
            else "Unit monitoring unavailable; showing readable Core jobs only. Run atlas login --status."
        )
    return result
