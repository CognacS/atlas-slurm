"""Carry OpenSSH bytes through Atlas's authenticated service WebSocket proxy."""

from contextlib import contextmanager
import logging
import socket
import threading
from urllib.parse import urlsplit, urlunsplit

from slurm_atlas.common.errors import AtlasError

PORT = 8081  # Application protocol port, not a cluster capacity/default.
CHUNK = 64 * 1024
LOGGER = logging.getLogger("slurm_atlas.ssh_wire")
LOGGER.disabled = True  # Never emit handshake Authorization headers.


def bridge(websocket, connection):
    """Forward bounded binary frames with backpressure; either EOF closes both."""
    from websockets.exceptions import ConnectionClosed

    def receive():
        try:
            for data in websocket:
                if not isinstance(data, bytes):
                    websocket.close(1003, "Binary SSH transport required")
                    break
                connection.sendall(data)
        except (ConnectionClosed, OSError):
            pass
        finally:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    receiver = threading.Thread(target=receive, daemon=True)
    receiver.start()
    try:
        while data := connection.recv(CHUNK):
            websocket.send(data)
    except (ConnectionClosed, OSError):
        pass
    finally:
        websocket.close()
        connection.close()
        receiver.join(timeout=5)


def serve():
    """The only backend destination is this container's key-authenticated sshd."""
    from websockets.sync.server import serve as websocket_server

    def handler(websocket):
        if websocket.request.path != "/ssh":
            websocket.close(1008, "Unknown transport path")
            return
        with socket.create_connection(("127.0.0.1", 2222), timeout=10) as connection:
            connection.settimeout(None)
            bridge(websocket, connection)

    with websocket_server(
        handler,
        "0.0.0.0",
        PORT,
        origins=[None],
        compression=None,
        max_size=CHUNK,
        max_queue=16,
        close_timeout=3,
        logger=LOGGER,
    ) as server:
        server.serve_forever()


def proxy_settings(core, project, native):
    """Use the official CLI's SDK token and X-Proxy-Host routing convention."""
    # Let the SDK validate/refresh its own credentials before the handshake.
    core.get("/api/auth")
    config = {
        key.lower(): value
        for key, value in core.dh.get_credentials_and_config().items()
    }
    proxy_value = config.get("dhcore_proxy") or ""
    if not isinstance(proxy_value, str) or any(
        ord(c) < 32 or ord(c) == 127 for c in proxy_value
    ):
        raise AtlasError("Invalid SDK proxy URL")
    proxy = urlsplit(proxy_value)
    if (
        proxy.scheme != "https"
        or not proxy.hostname
        or proxy.username
        or proxy.password
        or proxy.query
        or proxy.fragment
    ):
        raise AtlasError("Configure a trusted HTTPS DHCORE_PROXY through the Atlas SDK")
    token = config.get("dhcore_access_token")
    if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
        raise AtlasError("SDK access token unavailable; run atlas login")
    raw = core.get(f"/api/v1/-/{project}/runs/{native}")
    service = ((raw.get("status") or {}).get("service") or {}).get("url")
    if not isinstance(service, str) or any(
        ord(c) < 32 or ord(c) == 127 for c in service
    ):
        raise AtlasError("Atlas has not published the host service URL")
    target = urlsplit(service if "://" in service else "http://" + service)
    if (
        target.scheme not in ("http", "https")
        or not target.hostname
        or target.username
        or target.password
        or target.query
        or target.fragment
        or target.path not in ("", "/")
        or any(c in target.netloc for c in "\r\n")
    ):
        raise AtlasError("Invalid native host service URL")
    uri = urlunsplit(("wss", proxy.netloc, proxy.path.rstrip("/") + "/ssh", "", ""))
    return uri, {"Authorization": "Bearer " + token, "X-Proxy-Host": target.netloc}


@contextmanager
def proxy_tunnel(core, project, native):
    """Open one local-only SSH connection; tokens never enter argv or config files."""
    from websockets.sync.client import connect

    uri, headers = proxy_settings(core, project, native)
    try:
        websocket = connect(
            uri,
            additional_headers=headers,
            compression=None,
            open_timeout=15,
            close_timeout=3,
            max_size=CHUNK,
            max_queue=16,
            logger=LOGGER,
        )
    except Exception as exc:
        raise AtlasError(
            "Atlas SSH proxy connection failed ("
            + type(exc).__name__
            + "); check login and host status"
        ) from None
    # The sync client doesn't follow HTTP redirects. TLS verification remains on.
    try:
        listener = socket.create_server(("127.0.0.1", 0))
    except BaseException:
        websocket.close()
        raise
    listener.settimeout(0.25)
    stopped = threading.Event()
    accepted = []

    def forward():
        try:
            while not stopped.is_set():
                try:
                    connection, _ = listener.accept()
                    accepted.append(connection)
                    bridge(websocket, connection)
                    return
                except socket.timeout:
                    continue
        except OSError:
            pass

    worker = threading.Thread(target=forward, daemon=True)
    worker.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stopped.set()
        listener.close()
        websocket.close()
        for connection in accepted:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        worker.join(timeout=5)


def stream_connection(connection, source, destination):
    """Relay SSH stdio without putting diagnostics into the binary channel."""

    def send():
        try:
            read = getattr(source, "read1", source.read)
            while data := read(CHUNK):
                connection.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            try:
                connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    try:
        while data := connection.recv(CHUNK):
            destination.write(data)
            destination.flush()
    finally:
        connection.close()
        # stdin can remain open until OpenSSH tears down its ProxyCommand. Do
        # not wait on a blocked reader; it holds no remote credentials itself.


def proxy_main(argv):
    """One fresh authenticated connection for each OpenSSH ProxyCommand."""
    import argparse
    from contextlib import redirect_stdout
    import sys
    from types import SimpleNamespace

    parser = argparse.ArgumentParser(description="Atlas SSH binary transport")
    parser.add_argument("--project", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--owner")
    args = parser.parse_args(argv)
    output = sys.stdout.buffer
    try:
        with redirect_stdout(sys.stderr):
            from slurm_atlas.ssh.access import migrate_managed_commands
            from slurm_atlas.backend.core import Core

            migrate_managed_commands()
            from slurm_atlas.hosts.sessions import lookup

            core = Core()
            if args.owner:
                from slurm_atlas.backend.core import authenticated_username

                if authenticated_username(core) != args.owner:
                    raise AtlasError(
                        "Sign in with the account that owns this SSH alias"
                    )
            _, lookup_key, host = lookup(
                SimpleNamespace(name=args.host), core, {"project": args.project}
            )
            if host.get("state") != "READY" or host.get("transport") != "websocket":
                raise AtlasError("Remote host is not ready for SSH")
            from slurm_atlas.hosts.sessions import refresh_proxy_host_key

            refresh_proxy_host_key(host, lookup_key)
            from slurm_atlas.hosts.control import ensure_current

            try:
                ensure_current(core, args.project, lookup_key, host)
            except AtlasError:
                print(
                    "atlas: Host CLI update unavailable; SSH remains usable. Inspect atlas doctor.",
                    file=sys.stderr,
                )
            with proxy_tunnel(core, args.project, host["native_id"]) as port:
                with socket.create_connection(
                    ("127.0.0.1", port), timeout=15
                ) as connection:
                    connection.settimeout(None)
                    stream_connection(connection, sys.stdin.buffer, output)
        return 0
    except Exception as exc:
        # SDK exceptions can contain HTTP details. Never expose their payload.
        print(
            "atlas: SSH transport failed ("
            + type(exc).__name__
            + "); check login and host status",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    import sys

    if sys.argv[1:]:
        raise SystemExit(proxy_main(sys.argv[1:]))
    serve()
