"""Calling the model (06-model-features.md "Calling the model", R-MOD-01 to R-MOD-10): the one `claude -p` command, shared by
the briefing and the standup recap (and `bin/briefing`, `bin/standup`).

Interface for callers:

  find_program(name, configured)       the executable `claude` / `acli` is run as (R-MOD-04, R-MOD-41), or None
  tool_environment(program)            the environment of an outside tool: its directory first on PATH (R-MOD-03, R-MOD-34)
  with_rules(prompt, rules)            the prompt followed by the `prompt_rules` bullets (R-MOD-10)
  quoted(text)                         `'first 60 characters'` as the validators quote lines (R-MOD-18)
  attempt(config, text, check, prefix, emit) -> Outcome
        one attempt (R-MOD-09): the call, `check(output) -> (errors, value)`, and one more call with the same input when
        the output is rejected. `prefix` is `briefing` or `standup briefing` (the words of the log lines); `emit(line)`
        receives each `tracker.log` line (the tracker passes `log.log`, the preview commands print to stderr).
        `Outcome(ok, value, error)`: `value` is what `check` accepted, `error` the failure text (R-MOD-05 to R-MOD-09).
  call(config, text, prefix, emit)     one call, returning the output text or raising ModelError(error)

Nothing here touches the engine lock: a call can take minutes and must run on a worker thread (R-MOD-19).
"""
import os
import signal
import subprocess
from typing import Any, NamedTuple

CLAUDE_PLACES = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
DEFAULT_PATH = "/usr/bin:/bin"
LOG_TEXT_LIMIT = 300
REAP_SECONDS = 5
MAX_TIMEOUT = 2147483            # poll() takes milliseconds as a C int
NOT_FOUND = "claude not found (set claude_path in config.json)"


class ModelError(Exception):
    """A failed call; `str(error)` is the failure text of R-MOD-05 to R-MOD-08."""


class Outcome(NamedTuple):
    ok: bool
    value: Any
    error: str


def _executable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_program(name, configured):
    """The program to run: `configured` (a leading `~` is $HOME) when set, and only that file; else the first executable
    regular file `name` in `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin` (PATH is not searched). None when there is
    none (R-MOD-04, R-MOD-41, R-STO-52)."""
    if configured:
        path = os.path.abspath(os.path.expanduser(configured))
        return path if _executable(path) else None
    for place in CLAUDE_PLACES:
        path = os.path.join(os.path.expanduser(place), name)
        if _executable(path):
            return os.path.abspath(path)
    return None


def tool_environment(program, extra=None):
    """The tracker's environment with the directory of `program` put in front of PATH (an unset or empty PATH counts as
    `/usr/bin:/bin`), plus `extra` (R-MOD-03, R-MOD-34)."""
    env = dict(os.environ)
    env["PATH"] = "%s:%s" % (os.path.dirname(program), env.get("PATH") or DEFAULT_PATH)
    if extra:
        env.update(extra)
    return env


def home_folder():
    return os.environ.get("HOME") or os.path.expanduser("~")


def with_rules(prompt, rules):
    """`prompt` and its trailing newline, then a line `- <rule>` for each rule (R-MOD-10)."""
    return prompt + "\n" + "".join("- %s\n" % rule for rule in rules)


def quoted(text):
    """The first 60 characters of `text` in single quotes, or in double quotes when they hold a single quote and no double
    quote (R-MOD-18)."""
    text = text[:60]
    if "'" in text and '"' not in text:
        return '"%s"' % text
    return "'%s'" % text


def _one_line(text, limit=LOG_TEXT_LIMIT):
    return " ".join(str(text).split())[:limit]


def _timeout(config):
    """Seconds for `communicate`, or None for no limit: anything above the poll limit (a C int of milliseconds) counts as
    none, and a number too big for a float is compared before it is converted."""
    seconds = config.briefing_timeout_seconds
    if seconds > MAX_TIMEOUT or (isinstance(seconds, float) and seconds != seconds):
        return None
    return max(seconds, 0)


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def run_tool(argv, stdin_bytes, timeout, env, cwd):
    """Run `argv` in its own session (and process group) with `stdin_bytes` on its standard input and return
    (exit status, stdout bytes, stderr bytes). A call still running after `timeout` seconds (None: no limit) has its whole
    process group killed and raises TimeoutError; a program that cannot be started raises OSError. Any other exception
    kills the group too. Shared by the model call and the `acli` lookups."""
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd, start_new_session=True)
    try:
        out, err = proc.communicate(stdin_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            proc.communicate(timeout=REAP_SECONDS)       # a grandchild that left the group may hold the pipes
        except subprocess.TimeoutExpired:
            pass
        proc.wait()
        raise TimeoutError("timed out") from None
    except BaseException:
        _kill(proc)
        proc.wait()
        raise
    return proc.returncode, out, err


def call(config, text, prefix, emit):
    """Run `claude` once with `text` on its standard input and return its standard output (R-MOD-01 to R-MOD-08).
    Raises ModelError with the failure text; the log lines of R-MOD-07 and R-MOD-08 go to `emit`."""
    program = find_program("claude", config.claude_path)
    if program is None:
        raise ModelError(NOT_FOUND)
    argv = [program, "-p", "--model", config.briefing_model, "--tools", "", "--strict-mcp-config",
            "--no-session-persistence"]
    timeout = _timeout(config)
    try:
        code, out, err = run_tool(argv, text.encode("utf-8"), timeout, tool_environment(program, {"AGENT_TRACKER_IGNORE": "1"}),
                                  home_folder())
    except TimeoutError:
        raise ModelError("timed out after %ds" % int(timeout)) from None
    except (OSError, ValueError) as exc:         # UnicodeEncodeError is a ValueError
        emit("%s: could not run claude: %s" % (prefix, _one_line(repr(exc))))
        raise ModelError("could not run claude") from None
    if code != 0:
        message = err.decode("utf-8", "replace").strip()[:LOG_TEXT_LIMIT]
        if message:
            emit("%s: claude exited %d: %s" % (prefix, code, message))
        raise ModelError("claude exited %d" % code)
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError as exc:
        emit("%s: could not run claude: %s" % (prefix, _one_line(repr(exc))))
        raise ModelError("could not run claude") from None


def attempt(config, text, check, prefix, emit):
    """One attempt (R-MOD-09): call, check, and when the output is rejected call once more with the same input. A call
    that fails is never repeated."""
    errors = []
    for number in (1, 2):
        try:
            output = call(config, text, prefix, emit)
        except ModelError as exc:
            return Outcome(False, None, str(exc))
        errors, value = check(output)
        if not errors:
            return Outcome(True, value, "")
        emit("%s output rejected (try %d): %s" % (prefix, number, "; ".join(errors)))
    return Outcome(False, None, "output failed validation twice: " + errors[0])
