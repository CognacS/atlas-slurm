"""Match internal profiles without changing explicit reservations."""

from decimal import Decimal
import re

from slurm_atlas.common.errors import AtlasError


def image_repository(reference):
    """Remove a tag/digest while preserving a registry host with a port."""
    reference = reference.removeprefix("docker-pullable://").split("@", 1)[0]
    parent, separator, leaf = reference.rpartition("/")
    return parent + separator + leaf.split(":", 1)[0]


def amount(value):
    m = re.fullmatch(r"([0-9.]+)([KMGTPE]i|[kKMGTPE]|m)?", str(value))
    if not m:
        raise AtlasError(f"Unsupported Atlas resource quantity: {value}")
    number, suffix = m.groups()
    factors = {None: 1, "m": Decimal(".001")}
    for i, unit in enumerate("KMGTPE", 1):
        factors[unit + "i"] = 1024**i
        factors[unit] = 1000**i
    factors["k"] = 1000
    return Decimal(number) * factors[suffix]


def numeric_quantity(value):
    """Normalize Core number/format objects and Kubernetes quantity strings."""
    import math

    if isinstance(value, dict):
        value = value.get("number")
    try:
        number = float(amount(value))
    except (AtlasError, ArithmeticError, ValueError, TypeError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def memory_size(value):
    """Format a known byte quantity without inventing a value for missing data."""
    if value is None:
        return None
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f}{unit}"
        value /= 1024


def resolve(request, profiles, preferences=(), gpu_types=None, availability=None):
    """Pick a deterministic compatible profile without guessing GPU identity."""
    # Mapping is project metadata verified against applied specs/device evidence.
    gpu_types = gpu_types or {}
    wanted = {"cpu": request.cpus, "memory": request.memory}
    if request.gpus:
        wanted["nvidia.com/gpu"] = request.gpus
    eligible = []
    for profile in profiles:
        name = profile["id"]
        resources = profile.get("resources") or {}
        fixed, limits = resources.get("requests") or {}, resources.get("limits") or {}
        if any(k in fixed and amount(fixed[k]) != v for k, v in wanted.items()):
            continue
        if any(k in limits and amount(limits[k]) < v for k, v in wanted.items()):
            continue
        gpu = amount(limits.get("nvidia.com/gpu", fixed.get("nvidia.com/gpu", 0)))
        if gpu != request.gpus:
            continue
        if (
            request.gpu_type
            and gpu_types.get(name, "").lower() != request.gpu_type.lower()
        ):
            continue
        eligible.append(profile)
    if not eligible:
        raise AtlasError(
            "No verified compatible resource mapping. Explicit GPU type needs a verified project mapping."
        )
    order = {name: i for i, name in enumerate(preferences)}

    def priority(profile):
        # Unknown capacity sorts after observed capacity; zero is still known.
        free = (availability or {}).get(profile["id"])
        capacity = (
            (0 if free >= request.gpus else 1, -free) if free is not None else (2, 0)
        )
        return (*capacity, order.get(profile["id"], len(order)), profile["id"])

    eligible.sort(key=priority)
    selected = eligible[0]
    return {
        "profile": selected["id"],
        "resources": {
            "cpu": str(request.cpus),
            "mem": str(request.memory),
            **({"gpu": str(request.gpus)} if request.gpus else {}),
        },
        "limits": selected.get("resources", {}).get("limits", {}),
    }
