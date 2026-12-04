"""Explicit-Tab completion over command definitions and saved workspace metadata."""

from pathlib import PurePosixPath
import shlex

from prompt_toolkit.completion import Completer, Completion

FILE_ALIASES = frozenset(
    (
        "cd",
        "pwd",
        "ls",
        "tree",
        "stat",
        "cat",
        "tail",
        "find",
        "du",
        "mkdir",
        "cp",
        "mv",
        "rm",
    )
)


def shell_arguments(line):
    words = shlex.split(line)
    if words and words[0] == "help":
        words = [*words[1:], "--help"]
    if words and words[0] in FILE_ALIASES:
        words.insert(0, "file")
    return words


class WorkspaceCompleter(Completer):
    def get_completions(self, document, complete_event):
        from .cli import parser

        raw = document.text_before_cursor
        word = document.get_word_before_cursor(WORD=True)
        try:
            words = shlex.split(raw)
        except ValueError:
            return  # Unfinished quotes are edited manually, never guessed.
        complete_words = words[:-1] if word else words
        definitions = parser()
        if not complete_words:
            candidates = sorted(
                set(definitions.atlas_commands)
                | FILE_ALIASES
                | {"help", "exit", "quit"}
            )
            for candidate in candidates:
                if candidate.startswith(word):
                    yield Completion(candidate, start_position=-len(word))
            return
        if complete_words == ["file"]:
            for candidate in definitions.atlas_file_commands:
                if candidate.startswith(word):
                    yield Completion(candidate, start_position=-len(word))
            return
        if complete_words[0] in FILE_ALIASES:
            complete_words = ["file", *complete_words]
        if (
            len(complete_words) < 2
            or complete_words[0] != "file"
            or word.startswith("-")
        ):
            return
        command, operands = complete_words[1], complete_words[2:]
        if any(value.startswith("-") for value in operands):
            return  # Avoid treating option values as path operands.
        if command in (
            "cd",
            "ls",
            "tree",
            "stat",
            "cat",
            "tail",
            "find",
            "du",
            "rm",
            "mkdir",
            "download",
        ):
            remote = len(operands) == 0
        elif command in ("cp", "mv"):
            remote = len(operands) < 2
        else:
            remote = command == "upload" and len(operands) == 1
        if not remote:
            return
        yield from self.paths(word, command == "cd")

    def paths(self, word, directories_only):
        from . import config
        from .core import Core
        from .service import Service
        from .file_paths import current_directory, resolve_path, require_directory
        from .human_output import text

        try:
            choices = config.read()
            service = Service(Core(), choices)
            workspace = service.selected_workspace()
            saved = service.catalogue.read()["workspaces"][workspace]
            manifest = service.catalogue.manifest(saved["head"])
            files = manifest["files"]
            cwd = current_directory(choices["project"], saved["image"], workspace)
            prefix, _, partial = word.rpartition("/")
            base = prefix or ("/" if word.startswith("/") else ".")
            path = resolve_path(base, cwd, files)
            require_directory(path, files, manifest["conflicts"])
            for name, entry in sorted(files.items()):
                if str(PurePosixPath(name).parent) != path:
                    continue
                leaf = PurePosixPath(name).name
                if not leaf.startswith(partial) or (
                    directories_only and entry["type"] != "directory"
                ):
                    continue
                value = (word[: len(word) - len(partial)] if partial else word) + leaf
                if entry["type"] == "directory":
                    value += "/"
                yield Completion(
                    shlex.quote(value), start_position=-len(word), display=text(value)
                )
        except Exception:
            return  # Completion must not block using the shell when offline.
