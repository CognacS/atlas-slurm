"""Editing and recall use real editor key handling without contacting Atlas."""

import io
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit import PromptSession
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from slurm_atlas.shell_input import ShellHistory, command_reader, history_path


class ShellInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state" / "history"

    def prompt(self, keys, history=None):
        history = history or ShellHistory(self.path)
        with create_pipe_input() as pipe:
            session = PromptSession(history=history, input=pipe, output=DummyOutput())
            pipe.send_text(keys)
            return session.prompt("atlas> ")

    def test_left_right_insert_and_backspace(self):
        self.assertEqual(self.prompt("hep\x1b[Dl\x1b[CX\x7f\n"), "help")

    def test_home_end_and_delete(self):
        self.assertEqual(self.prompt("elp\x1b[Hh\x1b[FX\x1b[D\x1b[3~\n"), "help")

    def test_up_recalls_prior_session_command(self):
        self.prompt("squeue\n")
        self.assertEqual(self.prompt("\x1b[A\n"), "squeue")

    def test_up_and_down_navigate_current_session(self):
        with create_pipe_input() as pipe:
            session = PromptSession(
                history=ShellHistory(self.path), input=pipe, output=DummyOutput()
            )
            for keys, expected in (
                ("help\n", "help"),
                ("squeue\n", "squeue"),
                ("\x1b[A\x1b[A\x1b[B\n", "squeue"),
            ):
                pipe.send_text(keys)
                self.assertEqual(session.prompt("atlas> "), expected)

    def test_leading_space_and_blank_commands_not_persisted_or_recalled(self):
        history = ShellHistory(self.path)
        with create_pipe_input() as pipe:
            session = PromptSession(history=history, input=pipe, output=DummyOutput())
            for text in ("help", " hidden-sensitive-command", "  "):
                pipe.send_text(text + "\n")
                session.prompt("atlas> ")
            pipe.send_text("\x1b[A\n")
            self.assertEqual(session.prompt("atlas> "), "help")
        self.assertNotIn("sensitive", self.path.read_text())
        self.assertEqual(list(ShellHistory(self.path).load_history_strings()), ["help"])

    def test_appending_from_separate_sessions_does_not_replace_history(self):
        first, second = ShellHistory(self.path), ShellHistory(self.path)
        first.append_string("one")
        second.append_string("two")
        first.append_string("three")
        self.assertEqual(
            list(ShellHistory(self.path).load_history_strings()),
            ["three", "two", "one"],
        )

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_permissions_are_private_and_repaired(self):
        history = ShellHistory(self.path)
        history.append_string("help")
        self.path.chmod(0o644)
        self.path.parent.chmod(0o755)
        list(history.load_history_strings())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    @unittest.skipUnless(os.name == "posix", "POSIX links")
    def test_symlink_history_never_writes_or_reads_target(self):
        target = self.path.parent.parent / "target"
        target.write_text("unchanged")
        self.path.parent.mkdir()
        self.path.symlink_to(target)
        with patch("sys.stderr", io.StringIO()) as stderr:
            history = ShellHistory(self.path)
            history.append_string("do not write")
            self.assertEqual(list(history.load_history_strings()), [])
        self.assertEqual(target.read_text(), "unchanged")
        self.assertEqual(stderr.getvalue().count("cannot be saved/read"), 1)

    @unittest.skipUnless(os.name == "posix", "POSIX links")
    def test_hardlinked_history_is_not_modified(self):
        target = self.path.parent.parent / "target"
        target.write_text("unchanged")
        self.path.parent.mkdir()
        os.link(target, self.path)
        with patch("sys.stderr", io.StringIO()):
            ShellHistory(self.path).append_string("do not write")
        self.assertEqual(target.read_text(), "unchanged")

    def test_unavailable_history_keeps_editing_and_memory_recall(self):
        history = ShellHistory(self.path)
        with (
            patch.object(history, "prepare", side_effect=OSError("read-only")),
            patch("sys.stderr", io.StringIO()) as stderr,
            create_pipe_input() as pipe,
        ):
            session = PromptSession(history=history, input=pipe, output=DummyOutput())
            pipe.send_text("hep\x1b[Dl\n")
            self.assertEqual(session.prompt("atlas> "), "help")
            pipe.send_text("\x1b[A\n")
            self.assertEqual(session.prompt("atlas> "), "help")
        self.assertEqual(stderr.getvalue().count("cannot be saved/read"), 1)

    def test_control_c_and_eof_keep_standard_shell_control_flow(self):
        with self.assertRaises(KeyboardInterrupt):
            self.prompt("unfinished\x03")
        with self.assertRaises(EOFError):
            self.prompt("\x04")

    def test_nonterminal_input_does_not_create_editor_or_history(self):
        with (
            patch("sys.stdin.isatty", return_value=False),
            patch("slurm_atlas.shell_input.PromptSession") as session,
        ):
            self.assertIs(command_reader(), input)
        session.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_platform_state_directory_is_reused(self):
        with patch(
            "slurm_atlas.shell_input.user_state_path", return_value=self.path.parent
        ):
            self.assertEqual(history_path(), self.path)
