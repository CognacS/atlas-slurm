"""Compact job references, with lazy migration of historical submissions."""

from concurrent.futures import ThreadPoolExecutor
import json
import math


def compact(job, *, archived=False):
    created = job.get("created")
    if (
        isinstance(created, bool)
        or not isinstance(created, (int, float))
        or not math.isfinite(created)
    ):
        created = None
    return {
        "owner": job.get("owner"),
        "created": created,
        "native_id": job.get("native_id"),
        "interactive": bool(job.get("interactive")),
        "archived": archived,
    }


def remember(state, key, job):
    """Submission and its reference become visible in the same catalogue CAS."""
    state.setdefault("job_index", {})[key] = compact(job)


def references(service):
    """Read unknown archives once; a fresh inventory catches older clients too.

    Submission metadata is immutable. A cached archive summary therefore needs
    no repeated download, but LIST still checks additions/deletions so an older
    client cannot make @last silently stale.
    """
    snapshot = service.catalogue.read()
    known = snapshot.get("job_index", {})
    archived = {
        path.rsplit("/", 1)[1][:-5]: path
        for path in service.objects.list("jobs/")
        if path.endswith(".json")
    }
    rows = {
        key: value
        for key, value in known.items()
        if key in archived and value.get("archived")
    }
    missing = [(key, path) for key, path in archived.items() if key not in rows]

    def read(item):
        key, path = item
        saved = service.objects.get(path)
        return (key, compact(json.loads(saved[0]), archived=True)) if saved else None

    if missing:
        # Bounded parallel I/O is only for migration/new legacy archives; normal
        # indexed calls fetch no historical job bodies.
        with ThreadPoolExecutor(max_workers=min(8, len(missing))) as pool:
            for entry in pool.map(read, missing):
                if entry:
                    rows[entry[0]] = entry[1]
    for key, job in snapshot["jobs"].items():
        row = compact(job, archived=key in archived)
        # A stale live intent must not erase a native alias already acknowledged
        # in its immutable archive.
        previous = rows.get(key, known.get(key, {}))
        if row["native_id"] is None and previous.get("native_id"):
            row["native_id"] = previous["native_id"]
        rows[key] = row
    changes = {key: row for key, row in rows.items() if known.get(key) != row}
    if changes:

        def save(state):
            index = state.setdefault("job_index", {})
            for key, row in changes.items():
                # A newer live record may already have acquired its native ID.
                current = state["jobs"].get(key)
                if current:
                    summary = compact(current, archived=row["archived"])
                    summary["native_id"] = summary["native_id"] or row["native_id"]
                    index[key] = summary
                else:
                    index[key] = row

        service.catalogue.change(save)
    return rows
