#!/usr/bin/env python3
"""One fake for every outside tool the agent tracker runs, chosen by the name of the symlink it runs as.

Each call appends {"argv", "stdin", "env", "cwd"} to $AGENT_TRACKER_TEST_DIR/calls/<tool>.jsonl, then answers
from $AGENT_TRACKER_TEST_DIR/fakes/<tool>.json: a list of {"contains": [...], "stdout", "stderr",
"code", "delay", "times"}. The first rule whose strings all occur in the space-joined arguments wins; a rule with
`times` n (above 0) wins only for its first n matching calls, counted in fakes/<tool>.used.json, and is skipped
afterwards; no match exits 1 with a message on stderr. `ps` instead answers `ps -o <field>= -p <pid>` from fakes/ps.json
({"<pid>": {"lstart", "etime", "tty", "delay": {"<field>": seconds}}}, the delay optional); an unknown pid exits 1 with no output, like a missing process.
"""
import json
import os
import select
import sys
import time

STDIN_WAIT = 2.0  # seconds to wait for piped input; a pipe that stays open and silent counts as empty


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _read_stdin():
    """Everything piped to stdin until EOF; gives up (keeping what arrived) after STDIN_WAIT of silence."""
    if sys.stdin is None:
        return ""
    try:
        fd = sys.stdin.fileno()
        if os.isatty(fd):
            return ""
        chunks = []
        while select.select([fd], [], [], STDIN_WAIT)[0]:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except (OSError, ValueError):
        return ""
    return b"".join(chunks).decode("utf-8", "replace")


def _ps(root, args):
    table = _load(os.path.join(root, "fakes", "ps.json"), {})
    field = pid = None
    for i, a in enumerate(args[:-1]):
        if a == "-o":
            field = args[i + 1].rstrip("=")
        elif a == "-p":
            pid = args[i + 1]
    row = table.get(pid or "")
    if not isinstance(row, dict) or field not in row:
        return 1
    time.sleep(float((row.get("delay") or {}).get(field, 0)))
    sys.stdout.write(str(row[field]) + "\n")
    return 0


def main():
    tool = os.path.basename(sys.argv[0])
    root = os.environ.get("AGENT_TRACKER_TEST_DIR", "")
    if not root:
        sys.stderr.write("fake %s: AGENT_TRACKER_TEST_DIR is not set\n" % tool)
        return 2
    args = sys.argv[1:]
    stdin = _read_stdin()
    env = {k: v for k, v in os.environ.items() if k.startswith(("AGENT_TRACKER", "CLAUDE")) or k in ("HOME", "PATH")}
    with open(os.path.join(root, "calls", tool + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": args, "stdin": stdin, "env": env, "cwd": os.getcwd()}) + "\n")
    if tool == "ps":
        return _ps(root, args)
    joined = " ".join(args)
    used_path = os.path.join(root, "fakes", tool + ".used.json")
    for index, rule in enumerate(_load(os.path.join(root, "fakes", tool + ".json"), [])):
        if all(s in joined for s in rule.get("contains", [])):
            times = int(rule.get("times", 0))
            if times:
                used = _load(used_path, {})
                if used.get(str(index), 0) >= times:
                    continue
                used[str(index)] = used.get(str(index), 0) + 1
                with open(used_path, "w", encoding="utf-8") as f:
                    json.dump(used, f)
            time.sleep(float(rule.get("delay", 0)))
            sys.stdout.write(rule.get("stdout", ""))
            sys.stderr.write(rule.get("stderr", ""))
            return int(rule.get("code", 0))
    sys.stderr.write("fake %s: no canned answer for %r\n" % (tool, args))
    return 1


if __name__ == "__main__":
    sys.exit(main())
