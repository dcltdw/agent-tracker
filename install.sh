#!/bin/bash
# Installs the agent tracker (spec/08-install.md). All arguments go to the installer unchanged.
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P) || exit 1
. "$DIR/pick-python.sh"
pick_python
exec "$PYTHON" "$DIR/install_main.py" "$@"
