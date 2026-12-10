"""Palmimo Portal entry point for DarumaBot (see palmimo.toml ``command``).

Defaults to the device-free simulation. See README.md for modes.
"""

import sys

from daruma_bot.cli import main

if __name__ == "__main__":
    sys.exit(main())
