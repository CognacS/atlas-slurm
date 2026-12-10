"""Real byte forwarding and fail-closed SDK proxy configuration."""

import socket
import threading
import unittest
from unittest.mock import Mock, patch

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.transport import proxy_settings, proxy_tunnel, CHUNK
from websockets.sync.server import serve


class TransportTests(unittest.TestCase):
    def core(self, proxy="https://proxy.example", service="service.namespace:8081"):
        core = Mock()
        core.dh.get_credentials_and_config.return_value = {
            "dhcore_proxy": proxy,
            "dhcore_access_token": "test-token",
        }
        core.get.side_effect = (
            lambda path: {"username": "alice"}
            if path == "/api/auth"
            else {"status": {"service": {"url": service}}}
        )
        return core

    def test_uses_sdk_refresh_and_exact_native_service(self):
        core = self.core()
        uri, headers = proxy_settings(core, "project", "native")
        self.assertEqual(uri, "wss://proxy.example/ssh")
        self.assertEqual(
            headers,
            {
                "Authorization": "Bearer test-token",
                "X-Proxy-Host": "service.namespace:8081",
            },
        )
        self.assertEqual(core.get.call_args_list[0].args, ("/api/auth",))

    def test_rejects_downgrade_credentials_and_redirect_configuration(self):
        for origin in (
            "http://proxy.example",
            "https://user:secret@proxy.example",
            "https://proxy.example/?token=secret",
            "https://proxy.example/#fragment",
        ):
            with self.subTest(origin=origin), self.assertRaises(AtlasError):
                proxy_settings(self.core(origin), "p", "n")

    def test_rejects_non_service_destinations(self):
        for target in (
            "http://user:secret@service:8081",
            "ftp://service:8081",
            "service:8081/?target=elsewhere",
            "service:8081/path",
            "service:8081\r\nInjected: bad",
        ):
            with self.subTest(target=target), self.assertRaises(AtlasError):
                proxy_settings(self.core(service=target), "p", "n")

    def test_binary_stream_round_trip_and_eof(self):
        def echo(ws):
            for data in ws:
                ws.send(data)

        with serve(echo, "127.0.0.1", 0, compression=None, max_size=CHUNK) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            port = server.socket.getsockname()[1]
            # Plain WS is limited to this in-process loopback test. Production
            # settings reject HTTP and require the SDK-configured HTTPS origin.
            with patch(
                "slurm_atlas.ssh.transport.proxy_settings",
                return_value=(f"ws://127.0.0.1:{port}/ssh", {}),
            ):
                with proxy_tunnel(Mock(), "p", "n") as local:
                    with socket.create_connection(
                        ("127.0.0.1", local), timeout=5
                    ) as client:
                        payload = bytes(range(256)) * 1024
                        received = bytearray()
                        sender = threading.Thread(
                            target=client.sendall, args=(payload,)
                        )
                        sender.start()
                        while len(received) < len(payload):
                            received.extend(client.recv(CHUNK))
                        sender.join(timeout=5)
                        self.assertEqual(bytes(received), payload)
                with self.assertRaises(OSError):
                    socket.create_connection(("127.0.0.1", local), timeout=1)
            server.shutdown()
            worker.join(timeout=5)

    def test_proxycommand_preserves_binary_data_in_both_directions(self):
        import io
        from slurm_atlas.ssh.transport import stream_connection

        left, right = socket.socketpair()
        payload = bytes(range(256)) * 1024
        received = bytearray()

        def echo():
            with right:
                while data := right.recv(CHUNK):
                    received.extend(data)
                    right.sendall(data)

        worker = threading.Thread(target=echo)
        worker.start()
        output = io.BytesIO()
        stream_connection(left, io.BytesIO(payload), output)
        worker.join(timeout=5)
        self.assertEqual(received, payload)
        self.assertEqual(output.getvalue(), payload)

    def test_failures_do_not_print_credentials_or_backend_diagnostics(self):
        with (
            patch(
                "slurm_atlas.ssh.transport.proxy_settings",
                return_value=("wss://proxy.example/ssh", {"Authorization": "secret"}),
            ),
            patch(
                "websockets.sync.client.connect",
                side_effect=OSError("secret backend content"),
            ),
        ):
            with self.assertRaises(AtlasError) as raised:
                with proxy_tunnel(Mock(), "p", "n"):
                    self.fail("must not open a local tunnel")
        self.assertNotIn("secret", str(raised.exception))
