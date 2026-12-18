"""Questions and output of the installer (spec/08-install.md "How questions look", R-INS-06, R-INS-29, R-INS-30, R-INS-70)."""
import sys


class Cancelled(Exception):
    """The input ended or the user pressed Ctrl-C while the installer waited (R-INS-06)."""


def say(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def say_err(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def ask(prompt):
    """Print a prompt (no newline), read the next line of standard input (not echoed); end of input cancels."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        raise Cancelled()
    return line.strip()


def ask_yes_no(text, default=True):
    prompt = "%s %s " % (text, "[Y/n]" if default else "[y/N]")
    while True:
        answer = ask(prompt).lower()
        if answer == "":
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        say("Please answer y or n.")


def ask_text(text, default, parse):
    """A free-text question: an empty answer takes `default`; `parse(answer)` returns the value or raises ValueError(reason)."""
    prompt = "%s [%s] " % (text, default)
    while True:
        answer = ask(prompt) or default
        try:
            return parse(answer)
        except ValueError as exc:
            say("That doesn't look right (%s). Try again." % exc)


def pause(text="Press Enter when done. "):
    ask(text)


def manual_step(title, instructions, check, interactive):
    """R-INS-70: check; on failure (interactive) show the instructions and pause, up to three rounds, then check once more."""
    if check():
        return True
    if not interactive:
        return False
    for _ in range(3):
        say()
        say(title)
        for line in instructions:
            say(line)
        pause()
        if check():
            return True
    return False
