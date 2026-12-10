"""Entry point of the app bundle: `autodl cli …` runs the CLI (the window starts it that way,
since inside the bundle sys.executable is this app, not Python); anything else opens the window."""

import sys

from autodl import cli
from autodl import ui

if __name__ == "__main__":
    if sys.argv[1:2] == ["cli"]:
        sys.argv = ["autodl", *sys.argv[2:]]
        cli.main()
    else:
        ui.main()
