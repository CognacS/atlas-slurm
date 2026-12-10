"""Compatibility bridge for SSH helpers created before the package reorganization."""

from slurm_atlas.ssh.latest import main


if __name__ == "__main__":
    raise SystemExit(main())
