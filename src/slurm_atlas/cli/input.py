"""Portable terminal editing and private, best-effort local command history."""

import os
from pathlib import Path
import stat
import sys

from prompt_toolkit import PromptSession
from prompt_toolkit.history import FileHistory
from platformdirs import user_state_path


def history_path():
    return user_state_path("slurm-atlas", appauthor=False) / "history"


class ShellHistory(FileHistory):
    """Use the editor's history format; never record leading-space commands.

    FileHistory appends entries as commands are accepted, rather than replacing
    another session's file on exit. A failed disk write still leaves the accepted
    command in the editor's in-memory history.
    """

    def __init__(self, path):
        super().__init__(str(path))
        self.warned = False

    def prepare(self):
        path = Path(self.filename)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.parent.is_symlink() or path.is_symlink():
            raise OSError("History cannot use a symbolic link")
        if os.name == "posix":
            if path.parent.stat().st_uid != os.getuid():
                raise OSError("History directory belongs to another account")
            path.parent.chmod(0o700)
        flags = (
            os.O_CREAT
            | os.O_APPEND
            | os.O_WRONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("History must be a regular file with no other hard links")
            if os.name == "posix":
                if info.st_uid != os.getuid():
                    raise OSError("History belongs to another account")
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    def warn(self):
        if not self.warned:
            print(
                "atlas: Command history cannot be saved/read; in-session editing remains available.",
                file=sys.stderr,
            )
            self.warned = True

    def append_string(self, string):
        if not string.strip() or string[0].isspace():
            return
        super().append_string(string)

    def load_history_strings(self):
        try:
            self.prepare()
            return super().load_history_strings()
        except OSError:
            self.warn()
            return []

    def store_string(self, string):
        try:
            self.prepare()
            super().store_string(string)
        except OSError:
            self.warn()


def continuation_text(text):
    """Remove shell backslash-newline pairs without changing quoted literals.

    shlex does not implement this shell preprocessing itself. Track quotes and
    escaped characters only; leave tokenization and validation to shlex. A final
    unescaped backslash outside single quotes asks for another physical line.
    """
    result = []
    quote = None
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            if index + 1 == len(text):
                return "".join(result) + char, True
            following = text[index + 1]
            if following != "\n":
                result.extend((char, following))
            index += 2
            continue
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif char == quote:
                quote = None
        result.append(char)
        index += 1
    return "".join(result), False


def editing_session(history, **kwargs):
    """Keep continued physical lines in one editor buffer/history entry."""
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.completion import ThreadedCompleter
    from slurm_atlas.cli.completion import WorkspaceCompleter

    bindings = KeyBindings()

    @bindings.add("enter")
    def enter(event):
        buffer = event.current_buffer
        if continuation_text(buffer.text)[1]:
            buffer.cursor_position = len(buffer.text)
            buffer.insert_text("\n")
        else:
            buffer.validate_and_handle()

    return PromptSession(
        history=history,
        completer=ThreadedCompleter(WorkspaceCompleter()),
        complete_while_typing=False,
        key_bindings=bindings,
        multiline=True,
        prompt_continuation=lambda width, line, wrapped: "...> ",
        **kwargs,
    )


def command_reader():
    """Pipes retain plain input behavior and never load/write shell history."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return input
    return editing_session(ShellHistory(history_path())).prompt
