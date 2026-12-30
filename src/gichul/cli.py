"""Command line: mine, list, run, grade, report, export."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from . import __version__
from .exam import choose, load
from .export import to_gyeonjugi
from .grader import is_test
from .mine import candidates, detect_command, mine, python_for, read_issues
from .repo import GichulError, Repo
from .report import as_text, summarize, table
from .runner import AGENT, grade, run_all

NAME = re.compile(r"[\w-][\w.-]*")
WARNING = "This runs code from the repository's history on your machine, with your rights and your environment variables. A copy in a temporary folder is not a sandbox. If you trust the code, add --run-code."


def seconds(text: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh]?)", text.strip())
    if not m or float(m[1]) <= 0:
        raise argparse.ArgumentTypeError(f"give a time such as 90, 90s, 5m or 1h, not {text!r}")
    return float(m[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[m[2]]


def positive(text: str) -> int:
    if not re.fullmatch(r"[1-9]\d{0,5}", text):
        raise argparse.ArgumentTypeError(f"give a whole number from 1, not {text!r}")
    return int(text)


def dollars(text: str) -> float:
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        raise argparse.ArgumentTypeError(f"give an amount in dollars such as 2 or 0.50, not {text!r}")
    return float(text)


def words(text: str, what: str) -> list[str]:
    try:
        out = shlex.split(text)
    except ValueError as e:
        raise GichulError(f"{what} cannot be read: {e}") from e
    if not out:
        raise GichulError(f"{what} is empty.")
    return out


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gichul", description="Turn the history of your own repository into an exam for coding agents.")
    p.add_argument("--version", action="version", version=f"gichul {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def running(q) -> None:
        q.add_argument("--run-code", action="store_true", help="confirm that code from the repository may run on this machine")
        q.add_argument("--python", help="Python that runs the tests (default: the active environment, the repository's .venv, or this one)")

    q = sub.add_parser("mine", help="make an exam from a repository; without --run-code only show the candidates")
    q.add_argument("repo", nargs="?", default=".")
    q.add_argument("--out", help="folder for the exam (default: REPO-exam next to the repository)")
    q.add_argument("--test", help='test command, for example "npm test" or "{python} -m pytest -q {files}"')
    q.add_argument("--tests", action="append", default=[], metavar="GLOB", help="also treat these paths as tests, may be repeated")
    q.add_argument("--want", type=positive, default=20, help="stop after this many tasks (20)")
    q.add_argument("--commits", type=positive, default=300, help="look at this many commits, newest first (300)")
    q.add_argument("--since", help="only commits after this date, for example 2026-06-01")
    q.add_argument("--first-parent", action="store_true", help="follow the main branch and take each merge as one change")
    q.add_argument("--issues", metavar="FILE", help="issue texts, from: gh issue list --state all --limit 1000 --json number,title,body")
    q.add_argument("--repeats", type=positive, default=3, help="test runs before and after the change, to find flaky tests (3)")
    q.add_argument("--test-timeout", type=seconds, default=300.0, help="time limit for one test run (5m)")
    running(q)

    def exam(q) -> None:
        q.add_argument("exam", help="folder of the exam")

    def picks(q) -> None:
        q.add_argument("--task", action="append", default=[], metavar="ID", help="only this task, may be repeated")
        q.add_argument("--all", action="store_true", help="also use tasks whose text was held back")

    q = sub.add_parser("list", help="show the tasks and what is wrong with their text")
    exam(q)
    q.add_argument("--rejected", action="store_true", help="show the commits that were passed over, with the reason")

    q = sub.add_parser("run", help="let an agent take the exam; run again to continue")
    exam(q)
    picks(q)
    q.add_argument("--agent", help="agent command. The prompt replaces {prompt}, or goes in on standard input (default: claude -p)")
    q.add_argument("--name", default="default", help="name for this set of runs")
    q.add_argument("--runs", type=positive, default=2, help="runs per task (2)")
    q.add_argument("--jobs", type=positive, default=2, help="runs at the same time (2)")
    q.add_argument("--timeout", type=seconds, default=600.0, help="time limit for the agent in one run (10m)")
    q.add_argument("--max-time", type=seconds, help="start no new run after this time")
    q.add_argument("--max-cost", type=dollars, help="start no run that could pass this many dollars in all")
    running(q)

    q = sub.add_parser("grade", help="grade a folder in which someone worked on a task")
    exam(q)
    q.add_argument("task")
    q.add_argument("folder")
    running(q)

    q = sub.add_parser("report", help="pass rate, cost and time")
    exam(q)
    q.add_argument("--name", help="only this set of runs")
    q.add_argument("--json", action="store_true")

    q = sub.add_parser("export", help="write the exam as a gyeonjugi comparison of two agent setups")
    exam(q)
    q.add_argument("--out", required=True)
    q.add_argument("--variant", action="append", default=[], metavar="NAME=ARGS", help='a setup and its extra arguments, such as "small=--model haiku"; give two or more')
    picks(q)
    return p


def new_folder(path: Path) -> Path:
    path = path.resolve()
    if path.exists():
        raise GichulError(f"{path} exists already. Nothing was changed. Choose another --out.")
    return path


def do_mine(a) -> int:
    repo = Repo(a.repo)
    out = new_folder(Path(a.out) if a.out else repo.top.parent / f"{repo.top.name}-exam")
    if out.is_relative_to(repo.top):
        raise GichulError("The exam must lie outside the repository, or its tests would be collected with your own. Choose another --out.")
    if a.test:
        command = words(a.test, "--test")
    else:
        tree = repo.tree("HEAD")
        with_text = {p: v for p, v in tree.items() if (p.endswith(".py") and is_test(p)) or p == "setup.py" or p.endswith((".toml", ".cfg", ".ini", ".txt", ".in", ".yml", "Pipfile"))}
        command = detect_command(repo.texts(with_text))
    issues = read_issues(a.issues)
    if not a.run_code:
        found = [(c, r) for c, r in candidates(repo, a.commits, a.first_parent, a.since, a.tests)]
        good = [c for c, r in found if not isinstance(r, str)]
        print(f"{len(good)} of {len(found)} commits change source and tests together. The test command is: {' '.join(command)}")
        for c in good[: a.want]:
            print(f"  {c.sha[:8]} {c.date} {c.subject[:80]}")
        print(f"\nNothing was run and nothing was written. {WARNING}")
        return 0 if good else 1
    python = python_for(repo.top, a.python)
    print(f"Test command: {' '.join(command)}\nPython: {python}")
    got = mine(repo, out, command, python, want=a.want, limit=a.commits, first_parent=a.first_parent, since=a.since, extra=a.tests, issues=issues, timeout=a.test_timeout, repeats=a.repeats)
    n, r = len(got["tasks"]), len(got["rejected"])
    print(f"\n{n} task{'s' * (n != 1)} written to {out}, {r} commit{'s' * (r != 1)} passed over.")
    if not n:
        print(f"To try again, delete {out.name} first or choose another --out.")
        tried = [x for x in got["rejected"] if x["output"]]
        if tried:
            print(f"Last test output:\n{tried[-1]['output'][-800:]}")
            print("If a package is missing, name the Python that has it with --python.")
        return 1
    held = [t for t in load(out).tasks if t.held_back]
    if held:
        print(f"{len(held)} held back until you edit the text. See: gichul list {out.name}")
    print("The exam holds a copy of your code. Do not share it more widely than the repository.")
    return 0


def do_list(a) -> int:
    e = load(a.exam)
    if a.rejected:
        rows = [["commit", "reason", "subject"]] + [[r["commit"], r["reason"], r["subject"][:50]] for r in e.rejected]
        print(table(rows) if e.rejected else "No commit was passed over.")
        return 0
    rows = [["task", "date", "files", "lines", "state", "notes", "subject"]]
    for t in e.tasks:
        rows.append([t.id, t.data["date"], str(t.data["source_files"]), str(t.data["source_lines"]), "held back" if t.held_back else "ready", ", ".join(t.notes) or "-", t.data["subject"][:60]])
    print(table(rows) if e.tasks else "The exam has no tasks.")
    for t in e.tasks:
        if t.leaks:
            print(f"\n{t.id}: this line of the prompt is also in the solution: {t.leaks[0][:120]}")
        if t.vague:
            print(f"\n{t.id}: the commit message has almost no description.")
        if t.data["missing_issues"]:
            print(f"\n{t.id}: the commit refers to {', '.join(f'#{n}' for n in t.data['missing_issues'])}, whose text is not included. Give it with --issues when mining, or add it to the prompt.")
        if t.data["left_out"]:
            print(f"\n{t.id}: submodules or outside links were left out: {', '.join(t.data['left_out'][:3])}")
    if any(t.held_back for t in e.tasks):
        print(f"\nTasks that are held back are used after you edit tasks/ID/prompt.md in {e.folder}, or with --all.")
    return 0


def do_run(a) -> int:
    e = load(a.exam)
    if not NAME.fullmatch(a.name):
        raise GichulError("--name may have letters, digits, dots, hyphens and underscores.")
    tasks = choose(e, a.task, a.all)
    if not a.run_code:
        print(f"{len(tasks)} tasks with {a.runs} runs each. Nothing was run. {WARNING}")
        return 2
    agent = words(a.agent, "--agent") if a.agent else AGENT
    if os.path.dirname(agent[0]) and (found := shutil.which(agent[0])):
        agent = [os.path.abspath(found), *agent[1:]]  # the agent starts in another folder, where ./agent would not be found
    why = run_all(e, tasks, agent, python_for(None, a.python), name=a.name, runs=a.runs, jobs=a.jobs, timeout=a.timeout, max_time=a.max_time, max_cost=a.max_cost)
    print("\n" + as_text(summarize(e, a.name)))
    if why:
        print(f"\nStopped early: {why}. Run the same command again to continue.")
    return 1 if why else 0


def do_grade(a) -> int:
    e = load(a.exam)
    task = choose(e, [a.task], True)[0]
    folder = Path(a.folder)
    if not folder.is_dir():
        raise GichulError(f"There is no folder {a.folder}.")
    if not a.run_code:
        print(f"Nothing was run. {WARNING}")
        return 2
    ok, reason, text = grade(e, task, folder.resolve(), python_for(None, a.python))
    print(text[-3000:])
    print(f"\n{task.id}: {'PASS' if ok else 'FAIL, ' + reason}")
    return 0 if ok else 1


def do_report(a) -> int:
    e = load(a.exam)
    names = sorted(p.parent.name for p in (e.folder / "results").glob("*/runs.jsonl"))
    if a.name:
        if a.name not in names:
            raise GichulError(f"There are no runs called {a.name}. There are: {', '.join(names) or 'none'}.")
        names = [a.name]
    if not names:
        raise GichulError(f"There are no runs yet. Start with: gichul run {a.exam}")
    results = [summarize(e, n) for n in names]
    print(json.dumps(results, indent=1, ensure_ascii=False) if a.json else "\n\n".join(map(as_text, results)))
    if len(results) > 1 and not a.json:
        print("\nTo decide whether one setup is better than another, use gichul export.")
    return 0


def do_export(a) -> int:
    e = load(a.exam)
    variants = []
    for v in a.variant or ["haiku=--model haiku", "sonnet=--model sonnet"]:
        name, eq, args = v.partition("=")
        if not eq or not NAME.fullmatch(name):
            raise GichulError(f'Write a variant as NAME=ARGS, for example "small=--model haiku", not {v!r}.')
        variants.append((name, words(args, f"Variant {name}") if args.strip() else []))
    if len({n.casefold() for n, _ in variants}) < max(2, len(variants)):
        raise GichulError("Give at least two variants with different names.")
    tasks = choose(e, a.task, a.all)
    out = new_folder(Path(a.out))
    if out.is_relative_to(e.folder):
        raise GichulError("Export to a folder outside the exam.")
    to_gyeonjugi(e, tasks, out, variants)
    print(f"{len(tasks)} tasks and {len(variants)} variants written to {out}. In that folder: gyeonjugi check, gyeonjugi plan, gyeonjugi run.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    a = parser().parse_args(argv)
    try:
        return {"mine": do_mine, "list": do_list, "run": do_run, "grade": do_grade, "report": do_report, "export": do_export}[a.command](a)
    except GichulError as e:
        print(f"gichul: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"gichul: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("gichul: stopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
