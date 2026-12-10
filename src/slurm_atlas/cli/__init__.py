"""Command-line interface and stable console-script entry point."""


def main():
    from .app import main as run

    return run()
