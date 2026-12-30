"""Find commits that change source and tests together, and keep those whose tests really tell before from after."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .exam import FORMAT, clean_message, is_code, issue_numbers, needed_names, write_prompt
from .grader import copy_into, files_in, is_test, proof_in, run_tests
from .repo import Commit, GichulError, Repo

HELPERS = {"conftest.py", "__init__.py"}


@dataclass
class Candidate:
    commit: Commit
    source: dict[str, str]  # path to A, M, D or T
    tests: dict[str, str]
    run_files: list[str]


def python_for(repo: Path | None, given: str | None) -> str:
    """The Python that runs the tests: the one given, the active environment, the repository's own, or this one."""
    if given:
        found = shutil.which(given)
        if not found:
            raise GichulError(f"There is no Python at {given}.")
        return os.path.abspath(found)
    for env in [os.environ.get("VIRTUAL_ENV"), repo and repo / ".venv", repo and repo / "venv"]:
        for p in ("bin/python", "Scripts/python.exe") if env else ():
            if (Path(env) / p).is_file():
                return str((Path(env) / p).absolute())
    return sys.executable


def detect_command(files: dict[str, str]) -> list[str]:
    """pytest or unittest, from the settings files and test files at HEAD. `files` maps paths to text."""
    # No -q: together with a -q in the settings of the project, pytest would no longer say how many tests passed.
    pytest = ["{python}", "-m", "pytest", "{files}"]
    settings = "\n".join(t for p, t in files.items() if p in ("pyproject.toml", "setup.cfg", "tox.ini", "setup.py", "Pipfile", "environment.yml") or re.fullmatch(r"(requirements[^/]*|requirements/.*)\.(txt|in)", p))
    tests = [t for p, t in files.items() if p.endswith(".py") and is_test(p)]
    if "pytest.ini" in files or any(p.rpartition("/")[2] == "conftest.py" for p in files) or re.search(r"\bpytest\b", settings) or any(re.search(r"^\s*(import|from) pytest\b", t, re.M) for t in tests):
        return pytest
    if any(re.search(r"^\s*(import|from) unittest\b", t, re.M) for t in tests):
        return ["{python}", "-m", "unittest", "{files}"]
    if any(re.search(r"^def test_", t, re.M) for t in tests):
        return pytest
    raise GichulError('No pytest or unittest tests were found. Give the command, for example: --test "npm test" or --test "go test ./..."')


def _runs(path: str, extra: list[str]) -> bool:
    """Whether a test file is run by itself, and not only used by others."""
    name = path.rpartition("/")[2]
    if name in HELPERS:
        return False
    return not name.endswith(".py") or re.fullmatch(r"test_.*|.*_test\.py", name) is not None or any(fnmatchcase(path, e) for e in extra)


def sort_changes(repo: Repo, c: Commit, extra: list[str], first_parent: bool) -> Candidate | str:
    """A candidate, or the reason why the commit cannot be a task."""
    if not c.parents:
        return "first commit, there is nothing before it"
    if len(c.parents) > 1 and not first_parent:
        return "merge commit (use --first-parent to take each merge as one change)"
    changed = repo.changes(c.parents[0], c.sha)
    tests = {p: s for p, s in changed.items() if is_test(p, extra)}
    source = {p: s for p, s in changed.items() if p not in tests}
    if not any(is_code(p) for p in source):
        return "changes no source code"
    if not any(s != "D" for s in tests.values()):
        return "adds or changes no tests"
    run = [p for p, s in tests.items() if s != "D" and is_code(p) and _runs(p, extra)]
    if not run:
        return "changes only test helpers or test data"
    # A data file that is new and named in the tests belongs to the tests, wherever it lies.
    tree = repo.tree(c.sha)
    text = "\n".join(repo.texts({p: tree[p] for p in run}).values())
    for p in [p for p, s in source.items() if s == "A" and not is_code(p) and p.rpartition("/")[2] in text]:
        tests[p] = source.pop(p)
    return Candidate(c, source, tests, run)


def _tail(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1].strip()[:200] if lines else "no output"


def verify(task: Path, command: list[str], run_files: list[str], remove: list[str], solution_removes: list[str], python: str, timeout: float, repeats: int) -> tuple[str, str]:
    """Run the hidden tests without and with the solution, each time in a fresh copy. Returns (reason to reject or "", last output)."""

    def once(solved: bool) -> tuple[int | None, str]:
        with tempfile.TemporaryDirectory(prefix="gichul-", ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp).resolve() / "work"
            shutil.copytree(task / "start", folder, symlinks=True)
            if solved:
                for name in solution_removes:
                    (folder / name).unlink(missing_ok=True)
                copy_into(task / "solution", files_in(task / "solution"), folder)
            for name in remove:
                (folder / name).unlink(missing_ok=True)
            copy_into(task / "hidden", files_in(task / "hidden"), folder)
            return run_tests(folder, command, run_files, python, timeout)

    seen: dict[bool, list[bool]] = {False: [], True: []}
    for i in range(repeats):
        for solved in (False, True):
            code, text = once(solved)
            if code is None:
                return f"the tests took longer than {timeout:g} seconds", text
            seen[solved].append(code == 0)
            if len(set(seen[solved])) > 1:
                return f"flaky: the same tests on the same code passed and failed within {i + 1} tries", text
            if i == 0 and solved and code != 0:
                return f"the tests fail even with the change: {_tail(text)}", text
        if i == 0 and seen[False][0]:
            # one more look before calling it settled is not needed: a task that can pass untouched is useless
            return "the tests already pass without the change", text
    return "", text


def read_issues(path: str | None) -> dict[int, tuple[str, str]]:
    """The output of: gh issue list --state all --limit 1000 --json number,title,body"""
    if not path:
        return {}
    try:
        return {int(d["number"]): (str(d["title"]), str(d.get("body") or "")) for d in json.loads(Path(path).read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise GichulError(f"{path} is not a list of issues with number, title and body ({type(e).__name__}).") from e


def candidates(repo: Repo, limit: int, first_parent: bool, since: str | None, extra: list[str]):
    for c in repo.commits(limit, first_parent, since):
        yield c, sort_changes(repo, c, extra, first_parent)


def mine(repo: Repo, out: Path, command: list[str], python: str, *, want: int, limit: int, first_parent: bool, since: str | None, extra: list[str], issues: dict[int, tuple[str, str]], timeout: float, repeats: int, say=print) -> dict:
    out.mkdir(parents=True)
    result = {"format": FORMAT, "command": command, "extra": extra, "test_timeout": timeout, "repeats": repeats, "tasks": [], "rejected": []}
    try:
        for c, found in candidates(repo, limit, first_parent, since, extra):
            reason, text = (found, "") if isinstance(found, str) else ("", "")
            if not reason:
                task = out / "tasks" / c.sha[:8]
                try:
                    reason, text = _build(repo, found, task, command, python, issues, timeout, repeats)
                except (OSError, UnicodeError, GichulError) as e:
                    reason, text = f"its files cannot be used here: {type(e).__name__} {e}".replace(str(out), out.name), ""
                if reason:
                    shutil.rmtree(task, ignore_errors=True)
                else:
                    result["tasks"].append(task.name)
                say(f"{c.sha[:8]} {'kept    ' if not reason else 'rejected'} {c.subject}" + (f"\n         {reason}" if reason else ""))
            if reason:
                result["rejected"].append({"commit": c.sha[:8], "subject": c.subject, "reason": reason, "output": text[-2000:]})
            if len(result["tasks"]) >= want:
                break
    except KeyboardInterrupt:
        say("Stopped. The tasks found so far are kept.")
        for left in (out / "tasks").glob("*"):
            if left.name not in result["tasks"]:
                shutil.rmtree(left, ignore_errors=True)
    # Test output stays out of the file: it can hold paths of this machine, and the exam is meant to travel.
    kept = result | {"rejected": [{k: v for k, v in r.items() if k != "output"} for r in result["rejected"]]}
    (out / "exam.json").write_text(json.dumps(kept, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def _build(repo: Repo, found: Candidate, task: Path, command: list[str], python: str, issues: dict, timeout: float, repeats: int) -> tuple[str, str]:
    c, parent = found.commit, found.commit.parents[0]
    after = repo.tree(c.sha)
    for part in ("hidden", "solution"):
        (task / part).mkdir(parents=True)
    left_out = repo.write(repo.tree(parent), task / "start")
    repo.write({p: after[p] for p, s in found.tests.items() if s != "D"}, task / "hidden")
    repo.write({p: after[p] for p, s in found.source.items() if s != "D"}, task / "solution")
    remove = [p for p, s in found.tests.items() if s == "D"]
    solution_removes = [p for p, s in found.source.items() if s == "D"]
    reason, text = verify(task, command, found.run_files, remove, solution_removes, python, timeout, repeats)
    if reason:
        return reason, text

    def read(folder: str, names) -> dict[str, str]:
        return {p: (task / folder / p).read_text(encoding="utf-8", errors="replace") for p in names if (task / folder / p).is_file()}

    message = clean_message(c.message)
    linked = [(n, *issues[n]) for n in issue_numbers(c.message) if n in issues]
    linked = [(n, title, clean_message(body)) for n, title, body in linked]
    known = "\n".join([message] + [f"{t}\n{b}" for _, t, b in linked])
    names = needed_names(read("start", found.source), read("solution", found.source), "\n".join(read("hidden", found.run_files).values()), known)
    (task / "prompt.md").write_text(write_prompt(message, linked, names, command), encoding="utf-8")
    code = [p for p in found.source if is_code(p)]
    proof, count = proof_in(text)
    data = {
        "commit": c.sha,
        "date": c.date,
        "subject": c.subject,
        "issues": [n for n, _, _ in linked],
        "missing_issues": [n for n in issue_numbers(c.message) if n not in issues],
        "source_files": len(code),
        "source_lines": repo.lines_changed(parent, c.sha, code),
        "run_files": found.run_files,
        "remove": remove,
        "solution_removes": solution_removes,
        "left_out": left_out,
        "proof": proof,
        "count": count,
    }
    (task / "task.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return "", text
