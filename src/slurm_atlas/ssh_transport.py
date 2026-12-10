"""Compatibility entry point for previously generated OpenSSH ProxyCommands.

New code lives in slurm_atlas.ssh.transport. Keep this bridge so upgrading the
package cannot strand an existing SSH configuration before it can be refreshed.
"""

import sys

from slurm_atlas.ssh.transport import proxy_main, serve


if __name__ == "__main__":
    if sys.argv[1:]:
        raise SystemExit(proxy_main(sys.argv[1:]))
    serve()
