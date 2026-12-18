"""State shared by the installer's steps: options, paths, the notes, and `config.json` with its once-per-run backup."""
import json
import os

from .fsutil import write_atomic
from .install_files import backup_copy
from .install_ui import say


def read_config_object(path):
    """The parsed config when it is a JSON object, else None."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


class Context:
    def __init__(self, yes, no_launchd, port):
        self.yes = yes
        self.no_launchd = no_launchd
        self.port = port
        self.notes = []
        self.app = None
        self.state_dir = None
        self.worklog_dir = None
        self.python = None
        self.config_path = None
        self.cfg = {}
        self.saved = None            # the config as last written or read, to tell whether a save changes it
        self.backed_up = False
        self.hooks_installed = False
        self.drop_previous_background = False     # R-INS-108: the previous app's picture is not carried over

    @property
    def interactive(self):
        return not self.yes

    def note(self, text):
        if text and text not in self.notes:
            self.notes.append(text)

    def set_config_path(self, state_dir):
        self.state_dir = state_dir
        self.config_path = os.path.join(state_dir, "config.json")

    def save_config(self, announce=False):
        """R-INS-35/36: write `self.cfg` whole by replacement unless it equals what is there; one backup per run."""
        if self.cfg == self.saved:
            return False
        if os.path.exists(self.config_path) and not self.backed_up:
            backup_copy(self.config_path, "bak")
        self.backed_up = True        # after the first write the file is this run's own, not a previous one
        write_atomic(os.path.realpath(self.config_path), json.dumps(self.cfg, indent=2, ensure_ascii=False) + "\n", 0o600)
        self.saved = json.loads(json.dumps(self.cfg))
        if announce:
            say("Settings: wrote " + self.config_path)
        return True
