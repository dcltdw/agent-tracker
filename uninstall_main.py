"""Entry point of uninstall.sh: the app folder goes on sys.path and the uninstaller runs."""
import os
import sys

APP_ROOT = os.path.dirname(os.path.realpath(__file__))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from agent_tracker.uninstaller import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], APP_ROOT))
