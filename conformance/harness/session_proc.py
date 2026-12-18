"""Stand-in for one Claude Code process.

Runs bin/cc-hook as its own child for every event file dropped in its inbox, so the hook records this
process as the session's process. Kill it and the session's process is gone. Usage:
session_proc.py <inbox dir> <path to bin/cc-hook>. For event NNNN: NNNN.env.json (optional extra
environment, written first), then NNNN.json (the event); answers NNNN.done (the hook's stdout).
"""
import json
import os
import subprocess
import sys
import time


def main():
    inbox, hook = sys.argv[1], sys.argv[2]
    seen = set()
    while True:
        for name in sorted(os.listdir(inbox)):
            if not name.endswith(".json") or name.endswith(".env.json") or name in seen:
                continue
            seen.add(name)
            stem = name[:-len(".json")]
            env = dict(os.environ)
            extra = os.path.join(inbox, stem + ".env.json")
            if os.path.exists(extra):
                with open(extra, encoding="utf-8") as f:
                    env.update(json.load(f))
            with open(os.path.join(inbox, name), "rb") as f:
                r = subprocess.run([sys.executable, hook], stdin=f, capture_output=True, env=env)
            tmp = os.path.join(inbox, stem + ".part")
            with open(tmp, "wb") as f:
                f.write(r.stdout)
            os.replace(tmp, os.path.join(inbox, stem + ".done"))
        time.sleep(0.02)


if __name__ == "__main__":
    main()
