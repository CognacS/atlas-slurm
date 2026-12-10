"""Shell continuations must never become remote executable/argument newlines."""

from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import slurm_atlas.cli.app as cli
from slurm_atlas.cli.input import ShellHistory, continuation_text, editing_session


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "history"

    def split(self, text):
        text, pending = continuation_text(text)
        self.assertFalse(pending)
        return shlex.split(text)

    def test_exact_pasted_srun_shape_has_python_as_executable(self):
        line = (
            "srun -c 1 --mem 256M -t 2 "
            + "\\\n"
            + " python3 -c 'print(\"Hello from Atlas!\")'"
        )
        args = cli.parser().parse_args(self.split(line))
        self.assertEqual(args.workload, ["python3", "-c", 'print("Hello from Atlas!")'])

    def test_continuation_can_join_word_without_inserting_space(self):
        self.assertEqual(self.split("he" + "\\\n" + "lp"), ["help"])

    def test_double_quoted_continuation_joins_without_argument_split(self):
        self.assertEqual(
            self.split('echo "hello' + "\\\n" + 'world"'), ["echo", "helloworld"]
        )

    def test_single_quoted_backslash_newline_is_preserved(self):
        value = "hello" + "\\\n" + "world"
        self.assertEqual(self.split("echo '" + value + "'"), ["echo", value])

    def test_escaped_backslash_does_not_request_more_input(self):
        self.assertEqual(self.split("echo " + "\\" * 2), ["echo", "\\"])

    def test_odd_backslash_run_continues_and_preserves_literal_backslash(self):
        self.assertEqual(
            self.split("echo " + "\\" * 3 + "\n" + "word"), ["echo", "\\word"]
        )

    def test_escaped_quote_does_not_change_quote_state(self):
        self.assertEqual(
            self.split("echo \\" + "'" + "a" + "\\\n" + "b"), ["echo", "'ab"]
        )

    def test_trailing_escape_inside_single_quotes_is_not_a_continuation(self):
        raw = "echo 'literal" + "\\"
        self.assertFalse(continuation_text(raw)[1])
        with self.assertRaises(ValueError):
            shlex.split(continuation_text(raw)[0])

    def test_backslash_with_trailing_space_is_not_continuation(self):
        self.assertFalse(continuation_text("echo " + "\\ ")[1])

    def test_typed_continuation_has_single_history_entry_and_recall(self):
        history = ShellHistory(self.path)
        with create_pipe_input() as pipe:
            session = editing_session(history, input=pipe, output=DummyOutput())
            pipe.send_text("he" + "\\\n" + "lp\n")
            raw = session.prompt("atlas> ")
            self.assertEqual(self.split(raw), ["help"])
            pipe.send_text("\x1b[A\n")
            self.assertEqual(self.split(session.prompt("atlas> ")), ["help"])
        self.assertEqual(list(ShellHistory(self.path).load_history_strings()), [raw])

    def test_enter_continues_at_end_even_after_moving_cursor(self):
        with create_pipe_input() as pipe:
            session = editing_session(
                ShellHistory(self.path), input=pipe, output=DummyOutput()
            )
            pipe.send_text("he" + "\\" + "\x1b[H\n" + "lp\n")
            self.assertEqual(self.split(session.prompt("atlas> ")), ["help"])

    def test_bracketed_paste_is_normalized_as_one_command(self):
        raw = "srun -c 1 " + "\\\n" + " python3 -c 'print(1)'"
        with create_pipe_input() as pipe:
            session = editing_session(
                ShellHistory(self.path), input=pipe, output=DummyOutput()
            )
            pipe.send_text("\x1b[200~" + raw + "\x1b[201~\n")
            self.assertEqual(
                self.split(session.prompt("atlas> ")),
                ["srun", "-c", "1", "python3", "-c", "print(1)"],
            )

    def test_leading_space_continuation_is_not_stored(self):
        with create_pipe_input() as pipe:
            session = editing_session(
                ShellHistory(self.path), input=pipe, output=DummyOutput()
            )
            pipe.send_text(" he" + "\\\n" + "lp\n")
            self.assertEqual(self.split(session.prompt("atlas> ")), ["help"])
        self.assertEqual(list(ShellHistory(self.path).load_history_strings()), [])

    def test_cancelled_continuation_is_not_stored_or_executed(self):
        with create_pipe_input() as pipe:
            session = editing_session(
                ShellHistory(self.path), input=pipe, output=DummyOutput()
            )
            pipe.send_text("srun " + "\\\n" + "\x03")
            with self.assertRaises(KeyboardInterrupt):
                session.prompt("atlas> ")
        self.assertEqual(list(ShellHistory(self.path).load_history_strings()), [])

    def test_plain_input_collects_lines_before_dispatching(self):
        prompts = []
        lines = iter(["srun -c 1 " + "\\", "python3 -c 'print(1)'", "quit"])

        def read(prompt):
            prompts.append(prompt)
            return next(lines)

        with (
            patch("slurm_atlas.cli.input.command_reader", return_value=read),
            patch("slurm_atlas.backend.core.Core"),
            patch.object(cli, "dispatch", return_value=0) as dispatch,
        ):
            self.assertEqual(cli.main([]), 0)
        self.assertIn("...> ", prompts)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(
            dispatch.call_args.args[0].workload, ["python3", "-c", "print(1)"]
        )
