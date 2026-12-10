"""One command catalogue drives mode access and functional help grouping."""

GROUPS = {
    "Session and setup": ("login", "logout", "init", "status", "doctor"),
    "Environments": ("build", "image"),
    "Slurm jobs and resources": (
        "sbatch",
        "srun",
        "salloc",
        "squeue",
        "sacct",
        "sstat",
        "sinfo",
        "scontrol",
        "scancel",
        "job",
    ),
    "Hosts and connections": ("host",),
    "Workspaces": ("workspace",),
    "Backups and recovery": ("backup",),
    "Advanced and compatibility": ("storage", "file", "vscode"),
}
REMOTE = frozenset(GROUPS["Slurm jobs and resources"]) | {"login", "logout", "status"}
WITHOUT_PROJECT = {"squeue", "sacct", "sstat", "sinfo", "scontrol", "scancel", "doctor"}


def help_groups(remote=False):
    return "\n".join(
        name
        + ": "
        + ", ".join(command for command in commands if not remote or command in REMOTE)
        for name, commands in GROUPS.items()
        if any(not remote or command in REMOTE for command in commands)
    )
