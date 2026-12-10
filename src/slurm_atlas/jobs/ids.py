"""Unambiguous UID prefixes; full identifiers remain the storage/API identity."""

from os.path import commonprefix
import copy
import math
import re

from slurm_atlas.common.errors import AtlasError

MIN_PREFIX = 5
UID = re.compile(r"[a-fA-F0-9]{32}\Z")


def is_prefix(value):
    return (
        isinstance(value, str)
        and MIN_PREFIX <= len(value) < 32
        and bool(re.fullmatch(r"[a-fA-F0-9]+", value))
    )


def validate(value):
    if len(value) < MIN_PREFIX and re.fullmatch(r"[a-fA-F0-9]+", value):
        raise AtlasError("Job UID prefixes require at least five characters")


def matches(reference, *identifiers):
    validate(reference)
    return any(
        value == reference
        or (
            is_prefix(reference)
            and isinstance(value, str)
            and UID.fullmatch(value)
            and value.lower().startswith(reference.lower())
        )
        for value in identifiers
        if value is not None
    )


def identity(row):
    return row.get("project") or row.get("project_label"), row["id"]


def select(reference, rows, required=False):
    """Deduplicate CLI/native aliases, but never silently prefer an active job."""
    validate(reference)
    found = {}
    for row in rows:
        if matches(reference, row["id"], row.get("native_id")):
            found[identity(row)] = row
    if len(found) > 1:
        labels = sorted(
            (str(project) + ":" if project else "") + str(key) for project, key in found
        )
        raise AtlasError(
            "Ambiguous job reference "
            + reference
            + "; use more characters or --project. Matches: "
            + ", ".join(labels)
        )
    if not found:
        if required:
            raise AtlasError("No accessible job matches ID " + reference)
        return None
    return next(iter(found.values()))


def filter_rows(references, rows):
    selected = set()
    for reference in references:
        row = select(reference, rows)
        if row:
            selected.add(identity(row))
    return [row for row in rows if identity(row) in selected]


def abbreviations(values):
    """Only neighboring sorted UIDs can determine the shortest unique prefix."""
    ordered = sorted(
        {value for value in values if isinstance(value, str) and UID.fullmatch(value)},
        key=str.lower,
    )
    result = {}
    for index, value in enumerate(ordered):
        neighbors = ordered[max(0, index - 1) : index] + ordered[index + 1 : index + 2]
        length = max(
            [
                MIN_PREFIX,
                *(
                    len(commonprefix([value.lower(), other.lower()])) + 1
                    for other in neighbors
                ),
            ]
        )
        result[value] = value[:length]
    return result


def display_ids(rows):
    """Account for native aliases as well as the IDs displayed in the table."""
    short = abbreviations(row["id"] for row in rows)
    for row in rows:
        full = row["id"]
        if full not in short:
            continue
        length = len(short[full])
        while length < len(full):
            candidates = {
                identity(other)
                for other in rows
                if matches(full[:length], other["id"], other.get("native_id"))
            }
            if len(candidates) <= 1:
                break
            length += 1
        short[full] = full[:length]
    return short


def reference_jobs(service):
    # The concrete service supplies indexed metadata. Minimal service adapters
    # can retain the historical jobs interface without implementing an index.
    if callable(getattr(type(service), "references", None)):
        return service.references()
    return service.jobs(history=True, reconcile=False)


def last_submitted(service, interactive=False):
    """Resolve once from shared submission history, never from queue ordering."""
    from slurm_atlas.backend.core import authenticated_username

    owner = authenticated_username(service.core)
    submitted = [
        (job["created"], key)
        for key, job in reference_jobs(service).items()
        if job.get("owner") == owner
        and (not interactive or bool(job.get("interactive")))
        and isinstance(job.get("created"), (int, float))
        and not isinstance(job["created"], bool)
        and math.isfinite(job["created"])
    ]
    reference = "@lastint" if interactive else "@last"
    if not submitted:
        kind = "interactive job" if interactive else "job"
        raise AtlasError(
            "No recorded " + kind + " submitted by your account in the selected project"
        )
    newest = max(created for created, _ in submitted)
    latest = [key for created, key in submitted if created == newest]
    if len(latest) != 1:
        raise AtlasError(
            "Cannot determine "
            + reference
            + ": multiple submissions share the latest timestamp; use an explicit job ID"
        )
    return latest[0]


def expand_last(args, core, choices):
    """Normalize only job arguments; @last must never select a host/snapshot."""
    fields = {
        "squeue": "jobs",
        "sacct": "jobs",
        "sstat": "jobs",
        "scontrol": "id",
        "scancel": "ids",
        "job": "id",
        "file": "job",
    }
    field = fields.get(args.command)
    if field is None:
        return args
    value = getattr(args, field, None)
    if isinstance(value, list):
        references = value
    elif value:
        references = value.split(",")
    else:
        return args
    requested = {reference.strip() for reference in references} & {"@last", "@lastint"}
    if not requested:
        return args
    if not choices.get("project"):
        raise AtlasError(
            "Select a project or pass --project before using @last/@lastint"
        )
    from slurm_atlas.jobs.service import Service

    service = Service(core, choices)
    selected = {
        reference: last_submitted(service, interactive=True)
        if reference == "@lastint"
        else last_submitted(service)
        for reference in requested
    }
    resolved = [
        selected.get(reference.strip(), reference.strip()) for reference in references
    ]
    args = copy.copy(args)
    setattr(args, field, resolved if isinstance(value, list) else ",".join(resolved))
    # The resolved reference belongs to this project, even in account-wide views.
    args.project = choices["project"]
    return args


def service_id(service, reference):
    if reference in ("@last", "@lastint"):
        return last_submitted(service, interactive=reference == "@lastint")
    validate(reference)
    if not is_prefix(reference):
        return reference
    rows = [
        {
            "id": key,
            "native_id": job.get("native_id"),
            "project": service.config["project"],
        }
        for key, job in reference_jobs(service).items()
    ]
    return select(reference, rows, required=True)["id"]
