"""Put the real tests in place and run them.

This file stands alone: `gichul export` copies it next to the hidden tests as the check command of another tool.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

TEST_FOLDERS = {"test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures", "__snapshots__"}
TEST_NAMES = ("test_*.py", "*_test.py", "conftest.py", "*.test.*", "*.spec.*", "*_test.go", "*_spec.rb", "*_test.rb", "*Test.java", "*Tests.java", "*Test.kt", "*Tests.cs")
# Files in the top folder that change how tests run, or that Python would load in place of the test tool.
TOP_NAMES = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pytest.py", "unittest.py", "sitecustomize.py", "usercustomize.py", "pytest", "_pytest", "unittest"}
SKIP = {".git", ".gichul", "node_modules", ".venv", "venv"}
CACHES = {"__pycache__", ".pytest_cache"}
# What the test tools print when tests really ran. An exit code of 0 alone can also come from code that ends the process early.
# cargo writes "3 passed;" for each program, the last being the examples in the documentation, which are no hidden tests.
PROOF = {"pytest": r"\b(\d{1,9}) passed\b(?!;)", "unittest": r"\bRan (\d{1,9}) tests? in\b"}
COLOUR = re.compile(r"\x1b\[[0-9;]{0,20}m")

# Variables that point git at a repository, or tell a program where it was started from.
FROM_OUTSIDE = set(
    "OLDPWD GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_NAMESPACE GIT_PREFIX "
    "GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT GIT_SHALLOW_FILE GIT_GRAFT_FILE GIT_REPLACE_REF_BASE".split()
)

LIVE: set[subprocess.Popen] = set()
LOCK = threading.Lock()
STOPPED = threading.Event()


def is_test(path: str, extra: list[str] | tuple = ()) -> bool:
    """Whether a path with forward slashes belongs to the tests: a test file, or anything in a folder for tests."""
    parts = path.split("/")
    if parts[0] in TOP_NAMES or any(p in TEST_FOLDERS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], n) for n in TEST_NAMES) or any(fnmatch.fnmatchcase(path, e) for e in extra)


def _drop(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    elif p.is_symlink() or p.exists():
        p.unlink()


def files_in(folder: Path) -> list[str]:
    """Every file and link below a folder, with forward slashes. Links are not followed."""
    out = []
    for top, dirs, names in os.walk(folder):
        here = Path(top)
        names += [d for d in dirs if (here / d).is_symlink()]
        dirs[:] = [d for d in dirs if d not in SKIP | CACHES and not (here / d).is_symlink()]
        out += [(here / n).relative_to(folder).as_posix() for n in names]
    return sorted(out)


def copy_into(source: Path, names: list[str], folder: Path) -> None:
    """Copy files. Links and files that stand where a folder must be are removed, so nothing is written outside."""
    for name in names:
        target = folder
        for part in name.split("/")[:-1]:
            target = target / part
            if target.is_symlink() or target.is_file():
                target.unlink()
            target.mkdir(exist_ok=True)
        target = folder / name
        _drop(target)
        shutil.copy2(source / name, target, follow_symlinks=False)


def put_tests(folder: Path, start: Path, hidden: Path, remove: list[str], extra: list[str]) -> None:
    """Replace every test file in the folder: first the ones the agent started with, then the hidden ones."""
    for top, dirs, _ in os.walk(folder):
        for d in list(dirs):
            if d in CACHES:
                _drop(Path(top) / d)
                dirs.remove(d)
            elif d in SKIP:
                dirs.remove(d)
    for name in files_in(folder):
        linked_folder = (folder / name).is_symlink() and is_test(name + "/x", extra)
        if linked_folder or is_test(name, extra):
            _drop(folder / name)
    copy_into(start, [n for n in files_in(start) if is_test(n, extra)], folder)
    for name in remove:
        _drop(folder / name)
    copy_into(hidden, files_in(hidden), folder)


def without_git(env) -> dict[str, str]:
    return {k: v for k, v in env.items() if k not in FROM_OUTSIDE}


def environment(folder: Path) -> dict[str, str]:
    """The caller's environment, with src/ of this copy ahead of an installed version of the same package."""
    env = without_git(os.environ)
    env["PWD"] = str(folder)
    if (folder / "src").is_dir():
        env["PYTHONPATH"] = os.pathsep.join([str(folder / "src")] + [p for p in [env.get("PYTHONPATH")] if p])
    return env


def _kill(p: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        elif p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False)
    except (ProcessLookupError, PermissionError):
        pass


def call(command: list[str], folder: Path, timeout: float, text: str = "") -> tuple[int | None, str, str]:
    """Run without a shell. Returns (exit code or None after a timeout, output, errors). Raises OSError if it cannot start."""
    command = [shutil.which(command[0]) or command[0], *command[1:]]
    # Files and not pipes: something left running would hold a pipe open.
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        given.write(text.encode("utf-8", "replace"))
        given.seek(0)
        with LOCK:
            if STOPPED.is_set():
                raise OSError("stopped")
            p = subprocess.Popen(command, cwd=folder, stdin=given, stdout=out, stderr=err, env=environment(folder), start_new_session=os.name == "posix")
            LIVE.add(p)
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            _kill(p)
            p.wait()
            with LOCK:
                LIVE.discard(p)
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
        return code, texts[0], texts[1]


def stop_all() -> None:
    with LOCK:
        STOPPED.set()
        for p in LIVE:
            _kill(p)


def test_command(template: list[str], run_files: list[str], python: str) -> list[str]:
    out: list[str] = []
    for part in template:
        out += run_files if part == "{files}" else [part.replace("{python}", python)]
    return out


def run_tests(folder: Path, template: list[str], run_files: list[str], python: str, timeout: float) -> tuple[int | None, str]:
    code, out, err = call(test_command(template, run_files, python), folder, timeout)
    return code, (out + ("\n" + err if err.strip() else "")).strip()


def passed_count(text: str, tool: str) -> int:
    """How many tests ran to the end and were not skipped, from the last summary in the output."""
    text = COLOUR.sub("", text)
    found = list(re.finditer(PROOF[tool], text))
    if not found:
        return 0
    skipped = re.search(r"\bskipped=(\d{1,9})\b", text[found[-1].end() :]) if tool == "unittest" else None
    return int(found[-1][1]) - (int(skipped[1]) if skipped else 0)


def proof_in(text: str) -> tuple[str, int]:
    """Which test tool says in its output that tests passed, and how many. An empty name for tools that are not known here."""
    return next(((tool, n) for tool in PROOF if (n := passed_count(text, tool)) > 0), ("", 0))


def verdict(code: int | None, text: str, proof: str, count: int, timeout: float) -> str:
    """Why the tests did not pass, or an empty string if they did."""
    if code is None:
        return f"the tests took longer than {timeout:g} seconds"
    if code:
        return f"the tests ended with code {code}"
    n = passed_count(text, proof) if proof else count
    if n < count:
        return f"only {n} of {count} tests passed, the others were skipped or left out" if n > 0 else "the test command ended before any test ran"
    return ""


def main() -> int:
    """Used after export: grade the current folder with the tests that lie in .gichul next to this file."""
    here = Path(__file__).resolve().parent
    task = json.loads((here / ".gichul" / "task.json").read_text(encoding="utf-8"))
    put_tests(here, here / ".gichul" / "start", here / ".gichul" / "hidden", task["remove"], task["extra"])
    code, text = run_tests(here, task["command"], task["run_files"], sys.executable, task["timeout"])
    print(text[-5000:])
    reason = verdict(code, text, task["proof"], task["count"], task["timeout"])
    print(reason or "passed")
    return 1 if reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
