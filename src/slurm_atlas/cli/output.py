"""Readable terminal projections; machine-readable payloads stay behind --json."""

from datetime import datetime, timezone
from pathlib import PurePosixPath
import stat


def text(value):
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "".join(
        char if char.isprintable() else repr(char)[1:-1] for char in str(value)
    )


def details(value, indent=0):
    padding = " " * indent
    if isinstance(value, dict):
        if not value:
            print(padding + "None")
        for key, item in value.items():
            label = text(key).replace("_", " ").capitalize()
            if isinstance(item, (dict, list, tuple)):
                print(padding + label + ":")
                details(item, indent + 2)
            else:
                print(padding + label + ": " + text(item))
    elif isinstance(value, (list, tuple)):
        if not value:
            print(padding + "None")
        for item in value:
            if isinstance(item, (dict, list, tuple)):
                details(item, indent + 2)
            else:
                print(padding + "- " + text(item))
    else:
        print(padding + text(value))


def size(value):
    if not isinstance(value, (int, float)):
        return "-"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if amount < 1024 or unit == "PiB":
            return f"{amount:g}{unit}" if unit == "B" else f"{amount:.1f}{unit}"
        amount /= 1024


def modified(value):
    return (
        datetime.fromtimestamp(value / 1e9, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        if value is not None
        else "-"
    )


def permissions(row):
    if row.get("mode") is None:
        return "-"
    kind = {"directory": stat.S_IFDIR, "symlink": stat.S_IFLNK}.get(
        row["type"], stat.S_IFREG
    )
    return stat.filemode(kind | (row["mode"] & 0o777))


def file_name(row):
    name = text(row["path"])
    if row["type"] == "directory":
        name += "/"
    elif row["type"] == "symlink" and row.get("target"):
        name += " -> " + text(row["target"])
    if row.get("conflict"):
        name += " [CONFLICT]"
    return name


def file_result(args, result, table):
    command = args.file_command
    if command == "cd":
        return
    if command == "pwd":
        print(text(result["path"]))
    elif command == "ls":
        if args.long:
            rows = [
                {
                    "mode": permissions(row),
                    "size": size(row["size"]),
                    "modified": modified(row.get("mtime_ns")),
                    "name": file_name(row),
                }
                for row in result
            ]
            table(
                rows,
                columns={
                    "mode": "MODE",
                    "size": "SIZE",
                    "modified": "MODIFIED (UTC)",
                    "name": "NAME",
                },
            )
        else:
            for row in result:
                print(file_name(row))
    elif command == "tree":
        root = next((row for row in result if row.get("depth") == 0), None)
        print(file_name({**root, "path": args.path}) if root else text(args.path))
        for row in result:
            if row.get("depth", 1) == 0:
                continue
            display = {**row, "path": PurePosixPath(row["path"]).name}
            print("  " * max(1, row.get("depth", 1)) + file_name(display))
    elif command == "stat":
        fields = {
            "file": result.get("path", args.path),
            "type": result["type"],
            "size": size(result.get("size")),
            "mode": permissions(result),
            "modified UTC": modified(result.get("mtime_ns")),
        }
        if result.get("conflict"):
            fields["conflict"] = True
        if result.get("target") is not None:
            fields["target"] = result["target"]
        details(fields)
    elif command == "find":
        for row in result:
            print(text(row["path"]) + (" [CONFLICT]" if row.get("conflict") else ""))
    elif command == "du":
        for row in result:
            print(size(row["bytes"]) + "\t" + text(row["path"]))
    elif command in ("mkdir", "rm", "cp", "mv"):
        return  # Standard terminal commands are quiet on success.
    elif command == "upload":
        print("Uploaded " + text(args.source) + " -> " + text(args.destination))
    elif command == "download":
        print("Downloaded to " + text(result["downloaded"]))
    elif command == "conflicts" and args.action == "list":
        if result:
            table(result)
        else:
            print("No unresolved conflicts.")
    elif command == "conflicts" and args.action == "resolve":
        print("Resolved " + text(result["resolved"]))
    elif command == "conflicts" and args.action == "show":
        if not result:
            print("No conflict at this path.")
        else:
            print("Conflict: " + text(args.path))
            for name, entries in result.get("variants", {}).items():
                print("  " + text(name) + (":" if entries else ": deleted"))
                for path, entry in sorted(entries.items()):
                    print("    " + text(path) + " (" + text(entry["type"]) + ")")
    elif command == "snapshots" and args.action == "list":
        rows = [
            {
                "snapshot": text(row["id"]),
                "kind": row["kind"],
                "created": datetime.fromtimestamp(row["time"], timezone.utc).isoformat(
                    timespec="seconds"
                )
                if row.get("time") is not None
                else "-",
            }
            for row in result
        ]
        table(
            rows,
            columns={
                "snapshot": "SNAPSHOT",
                "kind": "KIND",
                "created": "CREATED (UTC)",
            },
        )
    else:
        details(result)
