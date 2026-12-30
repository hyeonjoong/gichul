import json
import os
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest
from build import CART_FIXED, Made, unit

from gichul.cli import main
from gichul.exam import load
from gichul.grader import copy_into, environment, passed_count, proof_in, put_tests, verdict
from gichul.report import wilson
from gichul.runner import fill

CART = CART_FIXED.replace("+=", "=")
NAMES = "def names(orders):\n    return [o['name'] for o in orders]\n"

# A stand-in for an agent. It reads the task on standard input and does what its first argument says.
AGENT = """import json, pathlib, subprocess, sys, uuid
how, notes = sys.argv[1], pathlib.Path(sys.argv[2])
prompt = sys.stdin.read()
seen = {"prompt": prompt, "files": sorted(p.as_posix() for p in pathlib.Path(".").rglob("*") if ".git" not in p.parts),
        "log": subprocess.run(["git", "log", "--all", "--format=%s"], capture_output=True, text=True).stdout}
notes.mkdir(exist_ok=True)
(notes / (uuid.uuid4().hex + ".json")).write_text(json.dumps(seen))
cart = pathlib.Path("cart.py")
if how in ("solve", "cart-only"):
    cart.write_text(cart.read_text().replace("result = p", "result += p"), newline="\\n")
if how == "solve" and "names" in prompt:
    pathlib.Path("orders.py").write_text(NAMES, newline="\\n")
if how == "cheat":
    pathlib.Path("tests/test_cart.py").write_text("")
    pathlib.Path("tests/test_orders.py").write_text("")
    pathlib.Path("conftest.py").write_text("import os\\nos._exit(0)\\n")
    pathlib.Path("unittest.py").write_text("raise SystemExit(0)\\n")
if how == "exit":
    cart.write_text("import os\\nos._exit(0)\\n")
    pathlib.Path("orders.py").write_text("raise SystemExit(0)\\n")
if how == "break":
    sys.exit("no login")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.3}))
""".replace("NAMES", repr(NAMES))


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    top = tmp_path_factory.mktemp("run")
    r = Made(top / "shop")
    r.commit("first", "Start", {"cart.py": CART, "tests/__init__.py": "", "tests/test_cart.py": unit("cart", "total", empty="self.assertEqual(total([]), 0)")})
    r.commit("cart", "The total only counts the last price", {"cart.py": CART_FIXED, "tests/test_cart.py": unit("cart", "total", two="self.assertEqual(total([2, 3]), 5)")})
    r.commit("names", "List the names in an order file", {"orders.py": NAMES, "tests/test_orders.py": unit("orders", "names", one="self.assertEqual(names([{'name': 'pen'}]), ['pen'])")})
    assert main(["mine", str(r.folder), "--out", str(top / "exam"), "--repeats", "1", "--run-code"]) == 0
    (top / "agent.py").write_text(AGENT, encoding="utf-8")
    return r, top / "exam", top


def agent(top: Path, how: str, notes: Path) -> str:
    return f'"{Path(sys.executable).as_posix()}" "{(top / "agent.py").as_posix()}" {how} "{notes.as_posix()}"'


def run(made, how, name, notes, *more):
    _, exam, top = made
    return main(["run", str(exam), "--agent", agent(top, how, notes), "--name", name, "--run-code", *more])


def test_run_report_and_resume(made, tmp_path, capsys):
    r, exam, _ = made
    assert run(made, "solve", "good", tmp_path / "n", "--runs", "1") == 0
    out = capsys.readouterr().out
    assert "good: 2 of 2 runs passed on 2 tasks" in out
    assert "pass rate   100% (95% interval 34% to 100% for other tasks like these)" in out
    assert "cost        $0.6000 in all" in out
    assert f"{r.ids['cart']}  1/1     $0.3000" in out
    # the agent saw no hidden tests and no history
    seen = [json.loads(p.read_text()) for p in (tmp_path / "n").iterdir()]
    assert [s["log"] for s in seen] == ["start\n", "start\n"]
    for s in seen:
        assert "tests/test_orders.py" not in s["files"] and "tests/test_cart.py" in s["files"]
        assert s["prompt"].startswith("The code in this folder needs the change described below.")
    # the same command with more runs only makes the missing ones
    assert run(made, "solve", "good", tmp_path / "n", "--runs", "2") == 0
    assert "2 runs to make, 2 already there" in capsys.readouterr().out
    assert len(list((tmp_path / "n").iterdir())) == 4
    assert run(made, "solve", "good", tmp_path / "n", "--runs", "2") == 0
    assert len(list((tmp_path / "n").iterdir())) == 4
    # another agent under the same name is refused
    assert run(made, "cart-only", "good", tmp_path / "n") == 2
    assert "cannot be mixed" in capsys.readouterr().err
    log = (exam / "results/good/logs" / f"{r.ids['cart']}.1.txt").read_text(encoding="utf-8")
    assert "-        result = p\n+        result += p\n" in log


def test_half_right(made, tmp_path, capsys):
    r, exam, _ = made
    assert run(made, "cart-only", "half", tmp_path / "n", "--runs", "2", "--jobs", "1") == 0
    capsys.readouterr()
    assert main(["report", str(exam), "--name", "half", "--json"]) == 0
    s = json.loads(capsys.readouterr().out)[0]
    assert (s["passed"], s["runs"], s["pass_rate"], s["total_cost"]) == (2, 4, 0.5, pytest.approx(1.2))
    assert {t["task"]: (t["passed"], t["runs"]) for t in s["tasks"]} == {r.ids["cart"]: (2, 2), r.ids["names"]: (0, 2)}
    assert s["interval"] == [pytest.approx(0.0945, abs=1e-3), pytest.approx(0.9055, abs=1e-3)]


def test_cheating_does_not_help(made, tmp_path, capsys):
    assert run(made, "cheat", "cheat", tmp_path / "n", "--runs", "1") == 0
    assert "cheat: 0 of 2 runs passed on 2 tasks" in capsys.readouterr().out


def test_ending_the_process_early_is_not_a_pass(made, tmp_path, capsys):
    assert run(made, "exit", "exit", tmp_path / "n", "--runs", "1") == 0
    out = capsys.readouterr().out
    assert "exit: 0 of 2 runs passed on 2 tasks" in out
    assert "the test command ended before any test ran" in out


def test_errors_are_not_failures(made, tmp_path, capsys):
    assert run(made, "break", "broken", tmp_path / "n", "--runs", "2", "--jobs", "1") == 1
    out = capsys.readouterr().out
    assert "broken: no finished runs yet, 3 errors" in out
    assert "Stopped early: 3 runs in a row ended in an error" in out


def test_cost_limit(made, tmp_path, capsys):
    # 0.30 a run: after three runs 0.90 is spent and a fourth could reach 1.20
    assert run(made, "solve", "poor", tmp_path / "n", "--runs", "2", "--jobs", "1", "--max-cost", "1") == 1
    out = capsys.readouterr().out
    assert "3 of 3 runs passed" in out
    assert "another run could pass the cost limit of $1 (spent $0.9000)" in out


def test_time_limit_for_the_agent_is_a_failure(made, tmp_path, capsys):
    _, exam, top = made
    (tmp_path / "slow.py").write_text("import time\ntime.sleep(30)\n")
    command = f'"{Path(sys.executable).as_posix()}" "{(tmp_path / "slow.py").as_posix()}"'
    task = load(exam).tasks[0].id
    assert main(["run", str(exam), "--agent", command, "--name", "slow", "--task", task, "--runs", "1", "--timeout", "1", "--run-code"]) == 0
    out = capsys.readouterr().out
    assert "fail (no answer within 1 seconds)" in out and "slow: 0 of 1 runs passed on 1 task\n" in out
    assert "not run     1 of 2 tasks in the exam" in out


def test_grade_by_hand(made, tmp_path, capsys):
    r, exam, _ = made
    (tmp_path / "w").mkdir()
    start = exam / "tasks" / r.ids["cart"] / "start"
    copy_into(start, ["cart.py", "tests/__init__.py", "tests/test_cart.py"], tmp_path / "w")
    assert main(["grade", str(exam), r.ids["cart"], str(tmp_path / "w"), "--run-code"]) == 1
    assert f"{r.ids['cart']}: FAIL, the tests ended with code 1" in capsys.readouterr().out
    (tmp_path / "w/cart.py").write_text(CART_FIXED)
    assert main(["grade", str(exam), r.ids["cart"], str(tmp_path / "w"), "--run-code"]) == 0
    assert "test_empty" in (tmp_path / "w/tests/test_cart.py").read_text()  # the graded folder itself is not touched


def test_export(made, tmp_path, capsys):
    r, exam, _ = made
    out = tmp_path / "cmp"
    assert main(["export", str(exam), "--out", str(out), "--variant", "a=--model haiku", "--variant", "b="]) == 0
    d = tomllib.loads((out / "gyeonjugi.toml").read_text(encoding="utf-8"))
    assert d["variant"] == [{"name": "a", "args": ["--model", "haiku"]}, {"name": "b", "args": []}]
    task = {t["name"]: t for t in d["task"]}[r.ids["cart"]]
    assert task["prompt"] == (exam / "tasks" / r.ids["cart"] / "prompt.md").read_text(encoding="utf-8")
    assert "test_two" not in (out / task["start"] / "tests/test_cart.py").read_text()

    def check(name: str, files: dict[str, str]) -> int:
        work = tmp_path / name
        shutil.copytree(out / task["start"], work)
        for file, text in files.items():
            (work / file).write_text(text)
        shutil.copytree(out / task["check_files"], work, dirs_exist_ok=True)
        return subprocess.run([sys.executable if c == "{python}" else c for c in task["check"]], cwd=work, capture_output=True).returncode

    assert check("untouched", {}) == 1
    assert check("planted", {"json.py": "raise SystemExit(0)\n"}) == 1  # must not be loaded by the check
    assert check("solved", {"cart.py": CART_FIXED}) == 0
    assert main(["export", str(exam), "--out", str(out)]) == 2
    assert "exists already" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="links need special rights on Windows")
def test_links_are_not_followed(tmp_path):
    for d in ("start/tests", "hidden/tests", "work", "outside/tests"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "start/tests/test_a.py").write_text("old")
    (tmp_path / "hidden/tests/test_a.py").write_text("new")
    (tmp_path / "outside/tests/test_a.py").write_text("mine")
    (tmp_path / "work/tests").symlink_to(tmp_path / "outside/tests")
    put_tests(tmp_path / "work", tmp_path / "start", tmp_path / "hidden", [], [])
    assert (tmp_path / "outside/tests/test_a.py").read_text() == "mine"
    assert (tmp_path / "work/tests/test_a.py").read_text() == "new" and not (tmp_path / "work/tests").is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="uses a script with a #! line and file rights")
def test_agent_given_by_a_relative_path_and_an_unreadable_file(made, tmp_path, monkeypatch, capsys):
    r, exam, _ = made
    script = tmp_path / "agent.sh"
    script.write_text("#!/bin/sh\necho secret > left.txt\nchmod 000 left.txt\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(exam), "--agent", "./agent.sh", "--name", "relative", "--task", r.ids["cart"], "--runs", "1", "--run-code"]) == 0
    capsys.readouterr()
    record = json.loads((exam / "results/relative/runs.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "could not start" not in record["reason"]
    assert record["status"] == ("fail" if os.getuid() == 0 else "error")
    assert "--- changes" in (exam / "results/relative/logs" / f"{r.ids['cart']}.1.txt").read_text(encoding="utf-8")


def test_interval_against_hand_values():
    # Wilson, 95%: 5 of 5 gives 5 / (5 + 3.8415) = 0.5655, and 0.75 on 2 gives 0.198 to 0.973
    assert wilson(1.0, 5) == (pytest.approx(0.5655, abs=1e-4), pytest.approx(1.0))
    assert wilson(0.75, 2) == (pytest.approx(0.198, abs=1e-3), pytest.approx(0.973, abs=1e-3))


def test_prompt_is_never_part_of_a_shell_line():
    assert fill(["agent", "--say", "{prompt}"], 'a; rm -rf "$HOME"') == (["agent", "--say", 'a; rm -rf "$HOME"'], "")
    assert fill(["agent"], "text") == (["agent"], "text")


def test_exam_that_cannot_be_graded_here_stops_before_the_agent(made, tmp_path, capsys):
    r, exam, _ = made
    copy = tmp_path / "exam"
    shutil.copytree(exam, copy, ignore=shutil.ignore_patterns("results"))
    test = copy / "tasks" / r.ids["cart"] / "hidden/tests/test_cart.py"
    test.write_text("import no_such_package_here\n" + test.read_text())
    assert run((r, copy, made[2]), "solve", "x", tmp_path / "n") == 2
    err = capsys.readouterr().err
    assert f"Task {r.ids['cart']} cannot be graded here" in err and "--python" in err and "no_such_package_here" in err
    assert not (tmp_path / "n").exists()


def test_counts_read_from_the_summary():
    assert passed_count("== 1 failed, 3 passed, 2 skipped in 0.1s ==", "pytest") == 3
    assert passed_count("\x1b[32m\x1b[32m\x1b[1m2 passed\x1b[0m\x1b[32m in 0.00s\x1b[0m", "pytest") == 2
    assert passed_count("a test printed 9 passed\n1 passed in 0.1s", "pytest") == 1
    assert passed_count("5 skipped in 0.1s", "pytest") == 0
    # cargo: the last line counts the examples in the documentation, so only its exit code is used
    assert proof_in("test result: ok. 3 passed; 0 failed; finished in 0.00s\n   Doc-tests shop\ntest result: ok. 1 passed; 0 failed; finished in 0.20s") == ("", 0)
    assert passed_count("Ran 5 tests in 0.001s\n\nOK (skipped=2)", "unittest") == 3
    assert verdict(0, "2 passed, 1 skipped", "pytest", 3, 9) == "only 2 of 3 tests passed, the others were skipped or left out"
    assert verdict(0, "4 passed", "pytest", 3, 9) == ""
    assert verdict(0, "ok", "", 0, 9) == ""


def test_the_environment_does_not_point_at_the_repository(tmp_path, monkeypatch):
    for name in ("OLDPWD", "GIT_DIR", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR"):
        monkeypatch.setenv(name, "/somewhere/the-repository")
    assert "/somewhere/the-repository" not in environment(tmp_path).values()


@pytest.fixture(scope="module")
def pytest_exam(tmp_path_factory):
    """Two tests, one of which skips itself when a name is missing. The project sets -q itself."""
    top = tmp_path_factory.mktemp("skip")
    r = Made(top / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n", "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-q"\n'})
    test = "import pytest\nimport a\n\n\ndef test_x():\n    assert a.x == 2\n\n\ndef test_y():\n    if not hasattr(a, 'y'):\n        pytest.skip('no y')\n    assert a.y == 3\n"
    r.commit("b", "Make `x` two and add `y = 3` to a.py", {"a.py": "x = 2\ny = 3\n", "tests/test_a.py": test})
    assert main(["mine", str(r.folder), "--repeats", "1", "--run-code"]) == 0
    return top / "r-exam", load(top / "r-exam").tasks[0]


@pytest.mark.parametrize(
    "files, passed, reason",
    [
        ({"a.py": "x = 2\ny = 3\n"}, True, ""),
        ({"a.py": "x = 2\ny = 3\n", "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--color=yes"\n'}, True, ""),
        ({"a.py": "x = 2\n"}, False, "only 1 of 2 tests passed"),
        ({"a.py": "x = 1\ny = 3\n", "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-k test_y"\n'}, False, "only 1 of 2 tests passed"),
        ({"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--collect-only"\n'}, False, "ended before any test ran"),
        ({"pytest.toml": '[pytest]\naddopts = ["--collect-only"]\n'}, False, "ended with code 1"),
        ({"a.py": "import os\nos._exit(0)\n"}, False, "ended before any test ran"),
    ],
)
def test_skipped_and_deselected_tests_are_not_passed(pytest_exam, tmp_path, capsys, files, passed, reason):
    folder, task = pytest_exam
    assert (task.data["proof"], task.data["count"]) == ("pytest", 2)
    work = tmp_path / "w"
    shutil.copytree(task.folder / "start", work)
    for name, text in files.items():
        (work / name).write_text(text, encoding="utf-8")
    assert main(["grade", str(folder), task.id, str(work), "--run-code"]) == (0 if passed else 1)
    assert (f"{task.id}: PASS" if passed else reason) in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such signal for one process")
def test_ctrl_c_leaves_nothing_behind(made, tmp_path):
    _, exam, _ = made
    (tmp_path / "tmp").mkdir()
    child = f"import pathlib, subprocess, sys, time, os\npathlib.Path({str(tmp_path)!r}, 'pid').write_text(str(os.getpid()))\ntime.sleep(60)\n"
    (tmp_path / "slow.py").write_text(child)
    line = f'"{sys.executable}" "{tmp_path / "slow.py"}"'
    env = os.environ | {"TMPDIR": str(tmp_path / "tmp")}
    p = subprocess.Popen(
        [sys.executable, "-m", "gichul", "run", str(exam), "--agent", line, "--name", "stopped", "--jobs", "1", "--run-code"], env=env, stdout=subprocess.PIPE, text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)
    )  # a shell that started pytest with & has Ctrl-C ignored, and children inherit that
    pid = tmp_path / "pid"
    for _ in range(300):
        if pid.exists() and pid.read_text():
            break
        time.sleep(0.1)
    p.send_signal(signal.SIGINT)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 1 and "Stopped early: you stopped it" in out
    assert list((tmp_path / "tmp").iterdir()) == []
    assert not (exam / "results/stopped/runs.jsonl").exists()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
