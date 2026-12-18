#!/bin/bash
# Takes the agent tracker's own entries out again (spec/08-install.md). All arguments go to the uninstaller unchanged.
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P) || exit 1
. "$DIR/pick-python.sh"
pick_python
exec "$PYTHON" "$DIR/uninstall_main.py" "$@"
