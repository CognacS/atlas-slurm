"""Small terminal presentation for login; authentication never depends on it."""

import os
import sys


class LoginDisplay:
    def __init__(self, *, status=False, json_mode=False):
        self.status = status
        self.json_mode = json_mode
        self.core_shown = False

    @staticmethod
    def line(text, *, success=False, warning=False, stream=None):
        stream = stream or sys.stdout
        # Keep redirected output and NO_COLOR terminals free of ANSI escapes.
        if (
            stream.isatty()
            and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb"
        ):
            color = "32" if success else "33" if warning else None
            if color:
                text = f"\033[{color}m{text}\033[0m"
        try:
            text.encode(stream.encoding or "utf-8")
        except UnicodeEncodeError:
            text = text.replace("✓", "[OK]").replace("→", "->").replace("…", "...")
        print(text, file=stream, flush=True)

    def progress(self, event):
        if self.status:
            return
        if self.json_mode:
            if event == "browser":
                self.line("Complete FBK sign-in in the browser.", stream=sys.stderr)
            return
        if event == "connecting":
            self.line("Connecting to Atlas…", stream=sys.stderr)
            self.line("", stream=sys.stderr)
        elif event == "core":
            self.line("✓ Core connected", success=True, stream=sys.stderr)
            self.core_shown = True
        elif event == "browser":
            self.line("→ Complete FBK sign-in in the browser.", stream=sys.stderr)

    def render(self, result):
        if self.status:
            self.line("SERVICE    STATUS")
            core_connected = result.get("core") == "authenticated"
            self.line(
                "Core       " + ("Connected" if core_connected else "Login required"),
                success=core_connected,
                warning=not core_connected,
            )
            connected = result.get("monitoring") == "authenticated"
            self.line(
                "Grafana    "
                + (
                    "Connected"
                    if connected
                    else "Not checked"
                    if result.get("monitoring") == "not_checked"
                    else "Login required"
                ),
                success=connected,
                warning=not connected,
            )
            self.line("")
            if connected:
                self.line("Account    Verified across both services")
                self.line("Storage    " + self.storage_label(result))
            else:
                self.line(
                    "Run atlas login to connect Grafana."
                    if core_connected
                    else "Run atlas login first to connect to Atlas."
                )
            return
        if not self.core_shown:
            self.line("✓ Core connected", success=True)
        self.line("✓ Grafana connected", success=True)
        self.line("✓ Account verified", success=True)
        if not result.get("session_reused"):
            self.line(
                "✓ Session saved in " + self.storage_label(result, sentence=True),
                success=True,
            )
        self.line("")
        self.line(
            "Already logged in."
            if result.get("session_reused")
            else "Logged in. Future commands will reuse this session."
        )

    @staticmethod
    def storage_label(result, sentence=False):
        if result.get("storage") == "plaintext":
            return (
                "a plaintext file (explicitly selected)"
                if sentence
                else "Plaintext file (explicitly selected)"
            )
        return "the system credential store" if sentence else "System credential store"
