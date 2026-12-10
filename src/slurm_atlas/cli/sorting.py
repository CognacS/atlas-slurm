"""Slurm-style table sort selection, with explicit Atlas column extensions."""

import os
from fractions import Fraction

from slurm_atlas.common.errors import AtlasError


# Short codes are case-sensitive Slurm format codes. Uppercase column names
# are Atlas extensions; do not reinterpret p (priority) as P (partition).
CODES = {
    "squeue": {
        "P": "partition",
        "i": "id",
        "j": "name",
        "u": "user",
        "t": "state",
        "M": "elapsed_seconds",
        "l": "time_limit_seconds",
        "D": "nodes",
        "N": "nodelist",
    },
    "sinfo": {
        "P": "partition",
        "R": "partition",
        "a": "avail",
        "l": "timelimit_seconds",
    },
}
COLUMNS = {
    "squeue": {
        "JOBID": "id",
        "PARTITION": "partition",
        "NAME": "name",
        "USER": "user",
        "ST": "state",
        "STATE": "state",
        "TIME": "elapsed_seconds",
        "TIME_LIMIT": "time_limit_seconds",
        "NODES": "nodes",
        "GPUS": "gpus",
        "NODELIST(REASON)": "nodelist_reason",
        "PROJECT": "project",
    },
    "sinfo": {
        "PARTITION": "partition",
        "AVAIL": "avail",
        "TIMELIMIT": "timelimit_seconds",
        "AVAILABLE": "available",
        "QUOTA": "quota_fraction",
        "QUOTA_USED": "quota_used",
        "QUOTA_TOTAL": "quota_total",
        "GPU-IDLE": "gpu_idle",
        "GPU-TOTAL": "gpu_total",
    },
}


def selected_order(args):
    """Explicit options override environment defaults; JSON ignores table sorts."""
    command = args.command
    if command not in CODES or getattr(args, "json", False):
        return []
    value = getattr(args, "sort", None)
    if value is None:
        value = os.environ.get(command.upper() + "_SORT") or None
    if value is None:
        return []
    if command == "sinfo" and (
        getattr(args, "capabilities", False) or getattr(args, "type", None) == "cpu"
    ):
        raise AtlasError(
            "sinfo --sort applies to the partition table, not the legacy capability view"
        )
    order = []
    for token in value.split(","):
        token = token.strip()
        reverse = token.startswith("-")
        field = token[1:] if token[:1] in ("+", "-") else token
        if len(field) == 1:
            key = CODES[command].get(field)
        else:
            key = COLUMNS[command].get(field.upper())
        if key is None:
            supported = (
                ", ".join(CODES[command]) + "; columns: " + ", ".join(COLUMNS[command])
            )
            raise AtlasError(
                f"Unsupported {command} sort field {field!r}. Supported codes: {supported}"
            )
        order.append((key, reverse))
    return order


def sort_value(row, field):
    if field == "time_limit_seconds":
        value = row.get("requested_limit_seconds") or row.get("native_limit_seconds")
    elif field == "nodelist":
        value = row.get("nodelist_reason")
        if value and value.startswith("("):
            value = None  # A pending reason is not an allocated node name.
    elif field == "quota_fraction":
        used, total = row.get("quota_used"), row.get("quota_total")
        # An inconsistent displayed quota or 0/0 has no known utilization ratio.
        value = (
            Fraction(used, total)
            if row.get("quota") is not None and used is not None and total and total > 0
            else None
        )
    else:
        value = row.get(field)
    if value is None or value == "" or value == "N/A":
        return None
    return value


def sort_rows(rows, order):
    """Stable multi-key sorting on raw numbers, with unknowns last both ways.

    Sorting least-significant keys first preserves the caller's existing order
    for full ties and avoids inventing another scheduler ordering policy.
    """
    result = list(rows)
    for field, reverse in reversed(order):
        known, unknown = [], []
        for row in result:
            value = sort_value(row, field)
            if value is None:
                unknown.append(row)
            else:
                known.append((value, row))
        known.sort(key=lambda item: item[0], reverse=reverse)
        result = [row for _, row in known] + unknown
    return result
