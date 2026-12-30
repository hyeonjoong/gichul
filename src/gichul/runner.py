"""Let an agent take the exam: every run in a fresh copy without history, graded in another fresh copy."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path

from .exam import Exam, Task
from .grader import call, copy_into, files_in, put_tests, run_tests, stop_all, verdict
from .repo import GichulError

# The prompt goes in on standard input. Edits are allowed, shell commands and personal settings are not.
AGENT = ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config", "--permission-mode", "acceptEdits"]
ERRORS_IN_A_ROW = 3


def fill(agent: list[str], prompt: str) -> tuple[list[str], str]:
    """The prompt becomes one argument in place of {prompt}, or goes in on standard input."""
    if any("{prompt}" in part for part in agent):
        return [part.replace("{prompt}", prompt) for part in agent], ""
    return agent, prompt


def read_result(stdout: str) -> dict:
    """The result object of `claude -p --output-format json`. Empty for other agents."""
    for text in (stdout, stdout.strip().rpartition("\n")[2]):
        try:
            d = json.loads(text)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            return d
    return {}


def _cost(d: dict) -> float | None:
    v = d.get("total_cost_usd")
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def new_history(folder: Path) -> None:
    """One commit with the starting files, so that tools that expect git work. Nothing of the real history is in it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    who = ["-c", "user.name=gichul", "-c", "user.email=gichul@localhost", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "core.autocrlf=false"]
    for args in (["init", "-q", "--template="], [*who, "add", "-A", "-f"], [*who, "commit", "-q", "--allow-empty", "--no-verify", "-m", "start"]):
        p = subprocess.run(["git", *args], cwd=folder, capture_output=True, env=env, check=False)
        if p.returncode:
            raise GichulError(f"git {args[-1]} failed in the copy: {p.stderr.decode('utf-8', 'replace').strip()}")


def difference(start: Path, folder: Path) -> str:
    """What the agent changed, as a readable diff."""
    out = []
    names = sorted(set(files_in(start)) | set(files_in(folder)))
    for name in names:
        sides = []
        for p in (start / name, folder / name):
            if p.is_symlink():
                sides.append(f"link to {os.readlink(p)}\n".encode())
            else:
                sides.append(p.read_bytes() if p.is_file() else b"")
        if sides[0] != sides[1]:
            if b"\0" in sides[0] + sides[1] or len(sides[0] + sides[1]) > 1_000_000:
                out.append(f"--- {name}: changed, not shown\n")
            else:
                old, new = (s.decode("utf-8", "replace").splitlines(keepends=True) for s in sides)
                out += [line if line.endswith("\n") else line + "\n" for line in difflib.unified_diff(old, new, name, name)]
    return "".join(out)


def grade(exam: Exam, task: Task, work: Path, python: str) -> tuple[bool, str, str]:
    """Copy the agent's folder, put the real tests in and run them. Returns (passed, reason, output)."""
    with tempfile.TemporaryDirectory(prefix="gichul-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp).resolve() / "work"
        shutil.copytree(work, folder, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        put_tests(folder, task.folder / "start", task.folder / "hidden", task.data["remove"], exam.extra)
        code, text = run_tests(folder, exam.command, task.data["run_files"], python, exam.test_timeout)
    reason = verdict(code, text, task.data["proof"], task.data["count"], exam.test_timeout)
    return not reason, reason, text


def solve(task: Task, folder: Path) -> None:
    """Fill a folder with the start and the real change."""
    shutil.copytree(task.folder / "start", folder, symlinks=True)
    for name in task.data["solution_removes"]:
        (folder / name).unlink(missing_ok=True)
    copy_into(task.folder / "solution", files_in(task.folder / "solution"), folder)


def check(exam: Exam, tasks: list[Task], python: str) -> None:
    """Before money is spent: the untouched start must fail and the real change must pass on this machine."""
    for task in tasks:
        with tempfile.TemporaryDirectory(prefix="gichul-", ignore_cleanup_errors=True) as tmp:
            solved = Path(tmp).resolve() / "solved"
            solve(task, solved)
            ok, reason, text = grade(exam, task, solved, python)
            if not ok:
                raise GichulError(f"Task {task.id} cannot be graded here: {reason} even with the real change. The tests need the same packages as when the exam was made. Python used: {python} (choose another with --python)\n{text[-600:]}")
            if grade(exam, task, task.folder / "start", python)[0]:
                raise GichulError(f"Task {task.id} is no use here: the tests pass without any change.")


def run_once(exam: Exam, task: Task, agent: list[str], python: str, timeout: float, log: Path) -> dict:
    """One run. The status is pass, fail, or error when the agent itself could not work."""
    with tempfile.TemporaryDirectory(prefix="gichul-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp).resolve() / "work"
        shutil.copytree(task.folder / "start", folder, symlinks=True)
        new_history(folder)
        command, text = fill(agent, task.prompt)
        t0 = time.monotonic()
        try:
            code, out, err = call(command, folder, timeout, text)
        except OSError as e:
            return {"status": "error", "reason": f"the agent could not start: {e}", "seconds": 0.0, "cost": None}
        d = read_result(out)
        r = {"status": "fail", "reason": "", "seconds": round(time.monotonic() - t0, 2), "cost": _cost(d)}
        tested = ""
        if code is None:
            r["reason"] = f"no answer within {timeout:g} seconds"
        elif (code != 0 or d.get("is_error")) and not str(d.get("subtype", "")).startswith("error_max"):
            r.update(status="error", reason=f"the agent ended with code {code}: {str(d.get('result') or err or out).strip()[-300:]}")
        else:
            try:
                ok, r["reason"], tested = grade(exam, task, folder, python)
                r["status"] = "pass" if ok else "fail"
            except (OSError, shutil.Error) as e:
                r.update(status="error", reason=f"grading could not be done: {e}")
        try:
            changes = difference(task.folder / "start", folder)
        except OSError as e:  # a file the agent made unreadable must not cost the result of a paid run
            changes = f"could not be shown: {e}"
        log.parent.mkdir(parents=True, exist_ok=True)
        parts = [f"{r['status']} {r['reason']}", "--- changes", changes, "--- tests", tested[-8000:], "--- agent output", out[-20000:], "--- agent errors", err[-5000:]]
        log.write_text("\n".join(parts) + "\n", encoding="utf-8", errors="replace")
        return r


def fingerprint(exam: Exam, task: Task, agent: list[str], timeout: float) -> str:
    """Changes when anything changes that could change the outcome."""
    h = hashlib.sha256(json.dumps([agent, timeout, exam.command, exam.extra, exam.test_timeout, task.data["proof"], task.data["count"], task.prompt, task.data["run_files"], task.data["remove"]]).encode())
    for part in ("start", "hidden"):
        for name in files_in(task.folder / part):
            p = task.folder / part / name
            data = os.readlink(p).encode() if p.is_symlink() else p.read_bytes()
            h.update(f"\0{part}/{name}\0{len(data)}\0".encode("utf-8", "surrogateescape") + data)
    return h.hexdigest()[:16]


@contextmanager
def only_one(folder: Path):
    """Keep a second run away from the same results. The system drops the lock when the process ends."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("a", encoding="utf-8") as f:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise GichulError(f"Another gichul run is writing to {folder.name}. Wait for it, or use another --name.") from None
        yield


def read_records(folder: Path) -> list[dict]:
    file, out = folder / "runs.jsonl", []
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines() if file.is_file() else []:
        try:
            r = json.loads(line)
            out.append({k: r[k] for k in ("task", "rep", "status", "reason", "seconds", "cost", "setup")})
        except (ValueError, KeyError, TypeError):
            continue  # a line cut short by a crash; that run is done again
    return out


def _add(folder: Path, r: dict) -> None:
    file = folder / "runs.jsonl"
    cut = file.exists() and file.stat().st_size > 0 and not file.read_bytes().endswith(b"\n")
    with file.open("a", encoding="utf-8", newline="\n") as f:
        f.write(("\n" if cut else "") + json.dumps(r) + "\n")


def run_all(exam: Exam, tasks: list[Task], agent: list[str], python: str, *, name: str, runs: int, jobs: int, timeout: float, max_time: float | None, max_cost: float | None, say=print) -> str:
    """Make the runs that are missing. Returns why it stopped early, or an empty string."""
    if (shutil.which(agent[0]) or "").lower().endswith((".cmd", ".bat")) and any("{prompt}" in part for part in agent):
        raise GichulError(f"{agent[0]} is a batch file, and Windows could run parts of the prompt as commands. Leave out {{prompt}}, so that it goes in on standard input.")
    folder = exam.folder / "results" / name
    with only_one(folder):
        records = read_records(folder)
        setup = {t.id: fingerprint(exam, t, agent, timeout) for t in tasks}
        if changed := sorted({r["task"] for r in records if setup.get(r["task"], r["setup"]) != r["setup"]}):
            raise GichulError(f"The agent command, time limit or task changed since the runs in results/{name} were made ({', '.join(changed[:4])}). Old and new runs cannot be mixed. Use another --name.")
        done = {(r["task"], r["rep"]) for r in records if r["status"] != "error"}
        todo = [(t, rep) for rep in range(runs) for t in tasks if (t.id, rep) not in done]
        if not todo:
            return ""
        say(f"Checking that {len({t.id for t, _ in todo})} tasks can be graded here.")
        check(exam, list({t.id: t for t, _ in todo}.values()), python)
        say(f"{len(todo)} runs to make, {len(done)} already there, {jobs} at a time.")
        return _work(exam, todo, agent, python, folder, records, setup, jobs, timeout, max_time, max_cost, say)


def _work(exam, todo, agent, python, folder, records, setup, jobs, timeout, max_time, max_cost, say) -> str:
    total, n, errors, why, t0 = len(todo), 0, 0, "", time.monotonic()
    pool, active = ThreadPoolExecutor(jobs), {}
    try:
        while todo or active:
            while todo and not why and len(active) < jobs:
                costs = [r["cost"] for r in records if r["cost"] is not None]
                most = max(costs, default=0.0)
                # A run cut off by the time limit reports no cost. It is counted as the most expensive one seen.
                spent = sum(costs) + most * sum(r["cost"] is None and r["status"] == "fail" for r in records)
                if max_time and time.monotonic() - t0 >= max_time:
                    why = f"the time limit of {max_time:g} seconds was reached"
                elif max_cost is not None and spent + most * (len(active) + 1) > max_cost:
                    why = f"another run could pass the cost limit of ${max_cost:g} (spent ${spent:.4f})"
                else:
                    task, rep = todo.pop(0)
                    log = folder / "logs" / f"{task.id}.{rep + 1}.txt"
                    active[pool.submit(run_once, exam, task, agent, python, timeout, log)] = (task, rep)
            if not active:
                break
            for f in wait(active, return_when=FIRST_COMPLETED).done:
                task, rep = active.pop(f)
                r = {"task": task.id, "rep": rep, **f.result(), "setup": setup[task.id]}
                _add(folder, r)
                records.append(r)
                n += 1
                errors = errors + 1 if r["status"] == "error" else 0
                cost = f" ${r['cost']:.4f}" if r["cost"] is not None else ""
                say(f"[{n}/{total}] {task.id} run {rep + 1}: {r['status']}{' (' + r['reason'] + ')' if r['reason'] else ''} {r['seconds']:.0f}s{cost}")
                if errors >= ERRORS_IN_A_ROW:
                    why = why or f"{errors} runs in a row ended in an error"
                if max_cost is not None and r["cost"] is None and r["status"] == "pass":
                    why = why or "this agent does not report its cost, so --max-cost cannot be kept. Use --max-time"
    except KeyboardInterrupt:
        why = "you stopped it"
        stop_all()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return why
