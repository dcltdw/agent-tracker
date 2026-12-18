#!/usr/bin/env python3
"""Checks that every testable spec rule is named by a conformance test, and that tests name only real rules.

Rules are lines in spec/*.md of the form `- **R-AREA-NN** text`; `(untestable: reason)` right after the
ID exempts a rule. Tests name rules on a `Rules:` line in their docstring. --matrix prints rule -> tests.

A rule whose text carries the word Quirk describes odd or buggy behaviour that a rebuild must copy. A test that pins
one adds a `Quirk: R-AREA-NN` line next to its `Rules:` line; that rule must exist, be tagged Quirk in the spec and
also be named on the test's `Rules:` line. The quirks and the tests that pin them are listed in the output.
"""
import ast
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(os.path.dirname(HERE), "spec")
AREAS = "STO|SES|ENG|LOG|PRW|MOD|DSH|INS"
RULE_RE = re.compile(r"^- \*\*(R-(?:" + AREAS + r")-\d{2,})\*\*( \(untestable: [^)]+\))?")
REF_RE = re.compile(r"\bR-[A-Z]+-\d{2,}\b")
QUIRK_RE = re.compile(r"\bQuirk\b")


def spec_rules():
    rules, dupes, quirks = {}, [], set()
    for path in sorted(glob.glob(os.path.join(SPEC, "*.md"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = RULE_RE.match(line)
                if m:
                    if m.group(1) in rules:
                        dupes.append(m.group(1))
                    rules[m.group(1)] = not m.group(2)
                    if QUIRK_RE.search(line):
                        quirks.add(m.group(1))
    return rules, dupes, quirks


def test_refs():
    refs, missing, quirk_refs = {}, [], {}
    for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
        mod = os.path.splitext(os.path.basename(path))[0]
        if mod == "test_00_harness":
            continue  # proves the harness, not the spec
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            for fn in [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]:
                tid = "%s.%s.%s" % (mod, cls.name, fn.name)
                lines = [l for l in (ast.get_docstring(fn) or "").splitlines() if l.strip().startswith("Rules:")]
                refs[tid] = REF_RE.findall(" ".join(lines))
                quirk_refs[tid] = REF_RE.findall(" ".join(
                    l for l in (ast.get_docstring(fn) or "").splitlines() if l.strip().startswith("Quirk:")))
                if not refs[tid]:
                    missing.append(tid)  # no Rules: line, or one that names no rule id
    return refs, missing, quirk_refs


def shadowed_members():
    """Names a test-case class defines that unittest.TestCase already has (e.g. a helper called `fail`)."""
    import unittest
    classes = {}  # class name -> every definition of it (the same name is used in several files)
    for path in sorted(glob.glob(os.path.join(HERE, "*.py")) + glob.glob(os.path.join(HERE, "harness", "*.py"))):
        with open(path, encoding="utf-8") as f:
            for node in ast.parse(f.read()).body:
                if isinstance(node, ast.ClassDef):
                    bases = [b.attr if isinstance(b, ast.Attribute) else getattr(b, "id", "") for b in node.bases]
                    classes.setdefault(node.name, []).append((bases, node, os.path.basename(path)))
    def is_case(name, seen=()):
        if name == "TestCase":
            return True
        return name in classes and name not in seen and any(
            is_case(b, seen + (name,)) for bases, _, _ in classes[name] for b in bases)
    def mixin_of_a_case(name):
        """A class that is a base of a test-case class, so that its members reach the test cases."""
        return any(name in bases and is_case(other) for other, defs in classes.items() for bases, _, _ in defs)
    allowed = ("setUp", "tearDown", "setUpClass", "tearDownClass")
    found = []
    for name, bases, node, fname in sorted(
            ((n, b, nd, f) for n, defs in classes.items() for b, nd, f in defs), key=lambda e: (e[0], e[3], e[2].lineno)):
        if name == "TrackerCase" or not (is_case(name) or mixin_of_a_case(name)):
            continue
        for item in node.body:
            names = [item.name] if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) else [
                t.id for a in (item.targets if isinstance(item, ast.Assign) else []) for t in [a] if isinstance(t, ast.Name)]
            found += ["%s.%s (%s) shadows a unittest.TestCase member" % (name, n, fname)
                      for n in names if hasattr(unittest.TestCase, n) and n not in allowed]
    return found


def repeated_classes():
    """Class names defined twice in one test module: the later one hides the earlier, whose tests then never run."""
    found = []
    for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
        with open(path, encoding="utf-8") as f:
            names = [n.name for n in ast.parse(f.read()).body if isinstance(n, ast.ClassDef)]
        found += ["%s defines class %s twice" % (os.path.basename(path), n) for n in sorted(set(names)) if names.count(n) > 1]
    return found


def main(argv):
    rules, dupes, quirks = spec_rules()
    refs, missing, quirk_refs = test_refs()
    covered = {}
    for tid, ids in refs.items():
        for r in ids:
            covered.setdefault(r, []).append(tid)
    problems = ["duplicate rule id: " + r for r in dupes]
    problems += ["test has no Rules: line naming a rule: " + t for t in missing]
    problems += ["%s names unknown rule %s" % (t, r) for t, ids in sorted(refs.items()) for r in ids if r not in rules]
    problems += ["testable rule has no test: " + r for r, ok in sorted(rules.items()) if ok and r not in covered]
    pinned = {}
    for tid, ids in sorted(quirk_refs.items()):
        for r in ids:
            if r not in rules:
                problems.append("%s has a Quirk: line naming unknown rule %s" % (tid, r))
            elif r not in quirks:
                problems.append("%s has a Quirk: line naming %s, which the spec does not tag Quirk" % (tid, r))
            elif r not in refs[tid]:
                problems.append("%s has a Quirk: line for %s that its Rules: line does not name" % (tid, r))
            else:
                pinned.setdefault(r, []).append(tid)
    problems += shadowed_members()
    problems += repeated_classes()
    problems += ["rule marked untestable but a test names it: " + r
                 for r, ok in sorted(rules.items()) if not ok and r in covered]
    if "--matrix" in argv:
        for r in sorted(rules):
            print("%s\t%s" % (r, ", ".join(covered.get(r, [])) or ("untestable" if not rules[r] else "-")))
    for p in problems:
        print(p, file=sys.stderr)
    for r in sorted(pinned):
        print("quirk %s pinned by %s" % (r, ", ".join(pinned[r])))
    print("%d quirk-tagged rules, %d pinned by a test with a Quirk: line" % (len(quirks), len(pinned)))
    print("%d rules (%d untestable), %d tests" % (len(rules), sum(1 for ok in rules.values() if not ok), len(refs)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
