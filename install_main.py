"""Entry point of install.sh: the app folder (the folder holding this file) goes on sys.path and the installer runs."""
import os
import sys

APP_ROOT = os.path.dirname(os.path.realpath(__file__))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from agent_tracker.installer import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], APP_ROOT))
