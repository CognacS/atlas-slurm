"""Fresh, attributed usage samples for sstat; no reservations become usage.

CPU is a rate in cores, memory is working set in bytes, and GPU gauges use the
verified deployed DCGM percent/MiB fields enriched with native Core run labels.
"""

from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import re
import time

import requests

from slurm_atlas.monitoring.auth import monitoring_session
from slurm_atlas.monitoring.capacity import DEFAULT_MAX_AGE, Observation
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import discover_sources

CPU = "dhcore_container_cpu_usage_seconds_total"
MEMORY = "dhcore_container_memory_working_set_bytes"
GPU = "dhcore_container_gpu_utilization"
GPU_MEMORY = "dhcore_container_gpu_memory_utilization"
# Bound GET query lengths rather than imposing a limit on selected jobs.
RUNS_PER_QUERY = 4
CPU_WINDOW_SECONDS = 120


def tagged(expression, name, value):
    return (
        "label_replace("
        + expression
        + ","
        + json.dumps(name)
        + ","
        + json.dumps(value)
        + ',"namespace",".*")'
    )


def query_expression(namespace, run_ids):
    ns = "namespace=" + json.dumps(namespace)
    selector = (
        ns
        + ',dhcore_framework="k8sjob",container!="",container!="POD",dhcore_run=~'
        + json.dumps("|".join(re.escape(key) for key in run_ids))
    )
    families = "|".join((CPU, MEMORY, GPU, GPU_MEMORY))
    raw = (
        "label_replace({"
        + selector
        + ',__name__=~"'
        + families
        + '"},"atlas_metric","$1","__name__","(.*)")'
    )
    values = tagged(raw, "atlas_stat", "value")
    # timestamp() must see the original selector. Relabeling first turns it
    # into an evaluated expression and can falsely report age zero.
    ages = " or ".join(
        tagged(
            tagged(
                "time() - timestamp(" + family + "{" + selector + "})",
                "atlas_metric",
                family,
            ),
            "atlas_stat",
            "age",
        )
        for family in (CPU, MEMORY, GPU, GPU_MEMORY)
    )
    cpu = tagged(
        tagged(
            "rate("
            + CPU
            + "{"
            + selector
            + ',cpu="total"}['
            + str(CPU_WINDOW_SECONDS)
            + "s])",
            "atlas_metric",
            CPU,
        ),
        "atlas_stat",
        "rate",
    )
    phase = "kube_pod_status_phase{" + ns + ',phase="Running"}'
    running = tagged(
        "(timestamp(" + phase + ") * (" + phase + " == 1))", "atlas_stat", "running"
    )
    assignments = tagged(
        "timestamp(" + GPU + "{" + ns + ',dhcore_run!=""})', "atlas_stat", "assignment"
    )
    return " or ".join((values, ages, cpu, running, assignments))


def finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    except (ValueError, TypeError):
        return None


def sample_key(labels):
    return tuple(
        sorted(
            (k, v)
            for k, v in labels.items()
            if k not in ("__name__", "atlas_stat", "atlas_metric")
        )
    )


def latest(candidates):
    """Choose the freshest scrape; tied conflicting replicas are unknown."""
    if not candidates:
        return None
    age = min(item["age"] for item in candidates)
    current = [item for item in candidates if abs(item["age"] - age) < 1e-6]
    first = current[0]
    if any(
        not math.isclose(item["value"], first["value"], rel_tol=1e-9, abs_tol=1e-9)
        for item in current
    ):
        return None
    return first


def project_samples(rows, jobs, namespace, when):
    """Join values to scrape ages and Core's current container identities."""
    values, ages = {}, {}
    running = set()
    assignments = defaultdict(set)
    for sample in rows:
        m = sample["metric"]
        if m.get("namespace") != namespace:
            continue
        kind = m.get("atlas_stat")
        value = finite(sample["value"][1])
        if value is None:
            continue
        if kind in ("running", "assignment"):
            age = when - value
            if not 0 <= age <= DEFAULT_MAX_AGE:
                continue
            if kind == "running":
                running.add(m.get("pod"))
            elif m.get("UUID") and m.get("dhcore_run"):
                assignments[(m["UUID"], m.get("pod"))].add(m["dhcore_run"])
            continue
        key = (m.get("atlas_metric"), sample_key(m))
        if kind == "age":
            ages[key] = value
        elif kind == "rate" or (kind == "value" and m.get("atlas_metric") != CPU):
            values[key] = (m, value)
    # Detect device reuse across live unit runs, not merely selected runs.
    device_owners = defaultdict(set)
    for (device, pod), owners in assignments.items():
        if pod in running:
            device_owners[device].update(owners)
    result = {}
    for job in jobs:
        expected = {(c["pod"], c["container"]): c for c in job["containers"]}
        groups = defaultdict(list)
        for key, (m, value) in values.items():
            if (
                m.get("dhcore_run") != job["native_id"]
                or m.get("dhcore_framework") != "k8sjob"
            ):
                continue
            container = (m.get("pod"), m.get("container"))
            core_container = expected.get(container)
            age = ages.get(key)
            if (
                core_container is None
                or container[0] not in running
                or age is None
                or age > DEFAULT_MAX_AGE
            ):
                continue
            uid = m.get("pod_uid") or m.get("uid")
            if core_container.get("uid") and uid != core_container["uid"]:
                continue
            family = key[0]
            if family in (CPU, MEMORY):
                container_id = core_container.get("container_id")
                if (
                    container_id
                    and m.get("id")
                    and container_id.split("://")[-1] not in m["id"]
                ):
                    continue
                if family == CPU and m.get("cpu") != "total":
                    continue
                group = (family, container)
            else:
                device = m.get("UUID")
                if not device or device_owners[device] != {job["native_id"]}:
                    continue
                if family == GPU and value > 100:
                    continue
                group = (family, device)
            groups[group].append(
                {
                    "value": value,
                    "age": age,
                    "pod": container[0],
                    "container": container[1],
                }
            )
        readings = {key: latest(items) for key, items in groups.items()}
        measured = {}
        field_ages = {}
        devices = []
        for family, field in ((CPU, "cpu_cores"), (MEMORY, "memory_bytes")):
            readings_for_field = [
                readings.get((family, container)) for container in expected
            ]
            if readings_for_field and all(readings_for_field):
                total = finite(sum(item["value"] for item in readings_for_field))
                if total is not None:
                    measured[field] = total
                    field_ages[field] = max(item["age"] for item in readings_for_field)
        device_ids = {
            device for family, device in readings if family in (GPU, GPU_MEMORY)
        }
        for device in sorted(device_ids):
            util = readings.get((GPU, device))
            memory = readings.get((GPU_MEMORY, device))
            devices.append(
                {
                    "uuid": device,
                    "util_percent": util["value"] if util else None,
                    "memory_bytes": finite(memory["value"] * 1024**2)
                    if memory
                    else None,
                }
            )
        count = job.get("gpus")
        for family, field, scale in (
            (GPU, "gpu_util_percent", 1),
            (GPU_MEMORY, "gpu_memory_bytes", 1024**2),
        ):
            items = [readings.get((family, device)) for device in device_ids]
            if count and len(device_ids) == count and items and all(items):
                total = finite(sum(item["value"] for item in items) * scale)
                if total is not None:
                    measured[field] = total
                    field_ages[field] = max(item["age"] for item in items)
        required = {"cpu_cores", "memory_bytes"}
        if count is None or count > 0:
            required.update(("gpu_util_percent", "gpu_memory_bytes"))
        missing = sorted(required - measured.keys())
        names = {
            "cpu_cores": "CPU usage",
            "memory_bytes": "memory usage",
            "gpu_util_percent": "GPU utilization",
            "gpu_memory_bytes": "GPU memory usage",
        }
        measured.update(
            availability="available"
            if not missing
            else "partial"
            if measured
            else "unavailable",
            reason="Missing, stale or ambiguous measurements: "
            + ", ".join(names[field] for field in missing)
            if missing
            else None,
            sample_age_seconds=max(field_ages.values()) if field_ages else None,
            field_age_seconds=field_ages,
            devices=devices,
        )
        result[job["native_id"]] = measured
    return result


def observe_statistics(core, jobs):
    when = time.time()
    result = {
        "jobs": {},
        "warnings": [],
        "observed_at": datetime.fromtimestamp(when, timezone.utc).isoformat(),
    }
    try:
        with monitoring_session(core) as (client, identity):
            source, _ = discover_sources(client)
            observation = Observation(client, when, DEFAULT_MAX_AGE)
            run_ids = sorted({job["native_id"] for job in jobs if job["native_id"]})
            for offset in range(0, len(run_ids), RUNS_PER_QUERY):
                chunk = run_ids[offset : offset + RUNS_PER_QUERY]
                selected = [job for job in jobs if job["native_id"] in chunk]
                rows = observation.query(
                    source,
                    "running statistics",
                    query_expression(identity["tenant"], chunk),
                )
                if rows is not None:
                    result["jobs"].update(
                        project_samples(rows, selected, identity["tenant"], when)
                    )
            result["warnings"].extend(observation.warnings)
    except (
        AtlasError,
        requests.RequestException,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ):
        result["warnings"].append(
            "Live statistics unavailable; run atlas login --status to check monitoring access"
        )
    for job in jobs:
        record = result["jobs"].get(job["native_id"])
        if record and record["reason"]:
            result["warnings"].append(job["id"] + ": " + record["reason"])
    return result
