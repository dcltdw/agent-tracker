#!/usr/bin/env python3
"""Entry point of the tracker process: puts the app root on sys.path and runs agent_tracker.app.main()."""
import os
import sys

APP_ROOT = os.path.dirname(os.path.realpath(__file__))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from agent_tracker.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
