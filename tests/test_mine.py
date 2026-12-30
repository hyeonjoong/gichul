import json
import subprocess
import sys
from pathlib import Path

import pytest
from build import Made, tricky, unit

from gichul.cli import main
from gichul.exam import DESCRIPTION, Task, clean_message, given_away, issue_numbers, judge, load, needed_names
from gichul.grader import is_test
from gichul.mine import detect_command
from gichul.repo import GichulError, Repo


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    top = tmp_path_factory.mktemp("shop")
    r = tricky(top / "shop")
    issues = [{"number": 12, "title": "Total is wrong", "body": "I bought two things and paid for one."}, {"number": 99, "title": "Other", "body": "not linked"}]
    (top / "issues.json").write_text(json.dumps(issues), encoding="utf-8")
    with pytest.MonkeyPatch.context() as m:
        m.setenv("GICHUL_FLAKY", str(top / "mark"))
        assert main(["mine", str(r.folder), "--out", str(top / "exam"), "--issues", str(top / "issues.json"), "--repeats", "2", "--run-code"]) == 0
    return r, top / "exam"


def test_kept_and_rejected(shop):
    r, folder = shop
    e = load(folder)
    label = {v: k for k, v in r.ids.items()}
    assert [label[t.id] for t in e.tasks] == ["branch", "renamed", "fixture", "vague", "leak", "new-parameter", "good"]
    reasons = {label[x["commit"]]: x["reason"] for x in e.rejected}
    assert reasons == {
        "merge": "merge commit (use --first-parent to take each merge as one change)",
        "main-moves": "changes no source code",
        "remove-broken": "changes no source code",
        "broken": "the tests fail even with the change: FAILED (failures=1)",
        "remove-flaky": "changes no source code",
        "flaky": "flaky: the same tests on the same code passed and failed within 2 tries",
        "already-passes": "the tests already pass without the change",
        "tests-only": "changes no source code",
        "docs": "changes no source code",
        "first": "first commit, there is nothing before it",
    }
    assert {label[t.id]: t.held_back for t in e.tasks if t.held_back} == {"leak": "gives the answer away", "vague": "says too little"}


def test_prompts_and_files(shop):
    r, folder = shop
    tasks = {t.id: t for t in load(folder).tasks}
    good = tasks[r.ids["good"]]
    assert good.prompt == (
        "The code in this folder needs the change described below. Make the change in the source files.\n\n"
        "Tests that you cannot see will check the result. They are run with `python -m unittest`.\n\n"
        "## Description\n\nfix: the total only counts the last price\n\nA cart with 2 and 3 should cost 5.\n\n"
        "### Issue: Total is wrong\n\nI bought two things and paid for one.\n"
    )
    assert "result = p" in (good.folder / "start/cart.py").read_text(encoding="utf-8")
    assert "test_two" not in (good.folder / "start/tests/test_cart.py").read_text(encoding="utf-8")
    assert "test_two" in (good.folder / "hidden/tests/test_cart.py").read_text(encoding="utf-8")
    assert "- `def total(prices, discount=0)` in `cart.py`" in tasks[r.ids["new-parameter"]].prompt
    fixture = tasks[r.ids["fixture"]]
    # the data file outside tests/ is named in the test, so the agent is not blamed for not having it
    assert (fixture.folder / "hidden/samples/none.json").is_file()
    assert not (fixture.folder / "start/samples").exists() and not (fixture.folder / "start/tests/data").exists()
    renamed = tasks[r.ids["renamed"]]
    assert renamed.data["remove"] == ["tests/test_orders.py"] and renamed.data["run_files"] == ["tests/test_order_names.py"]
    # nothing of the history travels with the exam's starting folders
    assert not list(folder.rglob(".git"))


def test_list_and_editing_a_prompt(shop, capsys):
    r, folder = shop
    leak = folder / "tasks" / r.ids["leak"] / "prompt.md"
    text = leak.read_text(encoding="utf-8")
    assert main(["list", str(folder)]) == 0
    out = capsys.readouterr().out
    assert f"{r.ids['leak']}: this line of the prompt is also in the solution: return round(value + 1e-9, 2)" in out
    assert f"{r.ids['vague']}: the commit message has almost no description." in out
    try:
        leak.write_text(text.replace("return round(value + 1e-9, 2)", "Round halves up, to cents."), encoding="utf-8")
        assert not {t.id: t for t in load(folder).tasks}[r.ids["leak"]].held_back
    finally:
        leak.write_text(text, encoding="utf-8")
    assert main(["list", str(folder), "--rejected"]) == 0
    assert "the tests already pass without the change" in capsys.readouterr().out


def test_nothing_runs_without_the_flag(shop, tmp_path, capsys):
    r, folder = shop
    assert main(["mine", str(r.folder), "--out", str(tmp_path / "new")]) == 0
    out = capsys.readouterr().out
    assert "10 of 17 commits change source and tests together. The test command is: {python} -m unittest {files}" in out
    assert "Nothing was run and nothing was written." in out
    assert not (tmp_path / "new").exists()
    assert main(["run", str(folder)]) == 2
    assert not (folder / "results").exists()
    assert main(["grade", str(folder), r.ids["good"], str(r.folder)]) == 2


def test_refuses_existing_and_inner_folders(shop, tmp_path, capsys):
    r, folder = shop
    assert main(["mine", str(r.folder), "--out", str(tmp_path), "--run-code"]) == 2
    assert "exists already" in capsys.readouterr().err
    assert main(["mine", str(r.folder), "--out", str(r.folder / "exam"), "--run-code"]) == 2
    assert "outside the repository" in capsys.readouterr().err


def test_first_parent_takes_a_merge_as_one_change(shop, tmp_path):
    r, _ = shop
    assert main(["mine", str(r.folder), "--out", str(tmp_path / "e"), "--first-parent", "--commits", "1", "--repeats", "1", "--run-code"]) == 0
    e = load(tmp_path / "e")
    assert [t.id for t in e.tasks] == [r.ids["merge"]]
    assert "## Description\n\nPrices may be given as text\n" in e.tasks[0].prompt
    assert "example/side" not in e.tasks[0].prompt


def test_missing_package_is_explained(tmp_path, capsys):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n"})
    r.commit("b", "Make x two times bigger", {"a.py": "x = 2\n", "tests/test_a.py": "import no_such_package_here\nfrom a import x\n\n\ndef test_x():\n    assert x == 2\n"})
    assert main(["mine", str(r.folder), "--repeats", "1", "--run-code"]) == 1
    out = capsys.readouterr().out
    assert "0 tasks written" in out and "no_such_package_here" in out and "--python" in out


def test_src_layout_and_custom_command(tmp_path):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"src/shapes/__init__.py": "def area(a, b):\n    return a + b\n", "run_checks.py": "import sys\nsys.path.insert(0, 'checks')\nimport area_check\n"})
    r.commit("b", "The area of a rectangle is wrong", {"src/shapes/__init__.py": "def area(a, b):\n    return a * b\n", "checks/area_check.py": "from shapes import area\nassert area(3, 4) == 12\n"})
    # without --tests the check is an ordinary file and the commit has no tests
    assert main(["mine", str(r.folder), "--test", "{python} run_checks.py", "--out", str(tmp_path / "none"), "--run-code"]) == 1
    assert main(["mine", str(r.folder), "--test", "{python} run_checks.py", "--tests", "checks/*", "--repeats", "1", "--run-code"]) == 0
    assert [t.data["run_files"] for t in load(tmp_path / "r-exam").tasks] == [["checks/area_check.py"]]
    r.commit("c", "The area of a square is wrong too, one side is enough", {"src/shapes/__init__.py": "def area(a, b=None):\n    return a * (b or a)\n", "checks/test_square.py": "from shapes import area\nassert area(3) == 9\n", "run_checks.py": "import sys\nsys.path.insert(0, 'checks')\nimport test_square\n"})
    assert main(["mine", str(r.folder), "--out", str(tmp_path / "e"), "--test", "{python} {files}", "--tests", "checks/*", "--commits", "1", "--repeats", "1", "--run-code"]) == 0
    assert load(tmp_path / "e").tasks[0].data["run_files"] == ["checks/test_square.py"]


def test_words():
    assert issue_numbers("fix (#12), closes a/b#7 and #12") == [12, 7]
    assert clean_message("Fix it well (#12)\n\nFixes #12\nSigned-off-by: A <a@example.org>\nSee https://example.org/a/b/pull/3\nOld text stays.") == "Fix it well\n\nOld text stays."
    assert clean_message("Merge pull request #3 from a/b\n\nBetter names") == "Better names"
    assert clean_message("Merge remote-tracking branch 'origin/x'\n\nBetter names") == "Better names"


@pytest.mark.parametrize(
    "message, text",
    [
        ("Change the link colour to #336699 on hover", "Change the link colour to #336699 on hover"),
        ("Change the link colour to #000000", "Change the link colour to #000000"),
        ("Retry #3 is never made (#12)", "Retry #3 is never made"),
        ("Fix #12: total is wrong", "total is wrong"),
        ("#12 Total is wrong (fixes #4, #5)", "Total is wrong"),
        ("Total is wrong\n\nCloses #12, closes a/b#13 and #14.", "Total is wrong"),
        ("Merge tag lists when two notes are joined\n\nBoth keep theirs.", "Merge tag lists when two notes are joined\n\nBoth keep theirs."),
        ("Generated with a wrong encoding, files break\n\nGenerated with [Claude Code](https://example.org)", "Generated with a wrong encoding, files break"),
        ("cc flags are ignored\n\ncc: a@example.org", "cc flags are ignored"),
    ],
)
def test_only_references_and_trailers_leave_the_text(message, text):
    assert clean_message(message) == text
    assert [p for p in ("tests/a.json", "a_test.py", "src/x.test.ts", "conftest.py", "pytest.ini", "src/contest.py", "latest/a.py", "src/pytest.py") if is_test(p)] == ["tests/a.json", "a_test.py", "src/x.test.ts", "conftest.py", "pytest.ini"]


def test_given_away():
    added = ["def f(x):", "    return x.strip().lower()", "    # Handle the empty name", "    limit = 30"]
    assert given_away("Names differ in case. Use `x.strip().lower()`.", added, "") == ["x.strip().lower()"]
    assert given_away("Handle the empty name", added, "") == []
    assert given_away("then return x.strip().lower()", added, "") == ["return x.strip().lower()"]
    assert given_away("Call `f(x)` with a name", added, "") == []


@pytest.mark.parametrize("text, how", [("Use a set instead of a list", True), ("Replace the loop with a sum", True), ("The total is wrong for two items", False)])
def test_text_that_tells_how(tmp_path, text, how):
    t = judge(Task("a", tmp_path, {}, f"{DESCRIPTION}\n\n{text}\n"))
    assert (t.how, t.held_back) == (how, "")


def test_needed_names():
    new = {"a.py": "class Box(dict):\n    def __init__(self, size):\n        pass\n\n    def add(self, thing, *, twice=False):\n        pass\n\n\ndef _inner():\n    pass\n\n\nLIMIT = 3\n"}
    got = needed_names({}, new, "from a import Box, LIMIT\nBox(3).add(1)", "Add a box")
    assert got == ["- `class Box(dict)` in `a.py`", "- `def __init__(self, size)` in class `Box` in `a.py`", "- `def add(self, thing, *, twice=False)` in class `Box` in `a.py`", "- `LIMIT` in `a.py`"]
    old = {"a.py": "def f(x):\n    return x\n"}
    assert needed_names(old, {"a.py": "def f(x, y=1):\n    return x\n"}, "f(1, 2)", "f takes `y`") == []


def test_needed_constants_fields_members_and_passed_on_names():
    new = {
        "shop/__init__.py": "from .guest import Guest\nfrom .table import tables as seating\n",
        "shop/guest.py": "LIMIT: int = 8\n\n\nclass Meal(Enum):\n    VEGAN = 1\n\n\n@dataclass\nclass Guest:\n    diet: Meal = Meal.VEGAN\n    unused: int = 0\n",
    }
    tests = "from shop import seating\nfrom shop.guest import LIMIT, Meal\nassert g.diet is Meal.VEGAN\n"
    assert needed_names({"shop/__init__.py": ""}, new, tests, "Guests have a meal") == [
        "- `seating` in `shop/__init__.py`",
        "- `LIMIT: int` in `shop/guest.py`",
        "- `class Meal(Enum)` in `shop/guest.py`",
        "- `VEGAN` in class `Meal` in `shop/guest.py`",
        "- `diet: Meal = Meal.VEGAN` in class `Guest` in `shop/guest.py`",
    ]


def test_since_takes_the_whole_day(tmp_path):
    r = Made(tmp_path / "r")
    day = r.commit("a", "Start", {"a.py": "x = 1\n"})  # at 10:00 UTC on 2026-03-01
    assert [c.sha[:8] for c in Repo(r.folder).commits(9, False, "2026-03-01")] == [day]
    assert Repo(r.folder).commits(9, False, "2026-03-03") == []


def test_repository_without_commits(tmp_path):
    r = Made(tmp_path / "r")
    with pytest.raises(GichulError, match="has no commits yet"):
        Repo(r.folder)


def test_detect_command():
    assert detect_command({"tests/test_a.py": "import unittest\n"}) == ["{python}", "-m", "unittest", "{files}"]
    assert detect_command({"tests/test_a.py": "import unittest\n", "requirements-dev.txt": "pytest\n"})[2] == "pytest"
    assert detect_command({"test_a.py": "def test_a():\n    pass\n"})[2] == "pytest"
    with pytest.raises(GichulError, match="--test"):
        detect_command({"package.json": "{}"})


def test_not_a_repository(tmp_path):
    with pytest.raises(GichulError, match="git rev-parse failed"):
        Repo(tmp_path)


def test_unit_helper_is_valid():
    compile(unit("a", "b", c="pass"), "x", "exec")


def test_korean_names_and_text(tmp_path, capsys):
    r = Made(tmp_path / "r")
    r.commit("a", "시작", {"요금.py": "def 합계(값):\n    return 0\n"})
    r.commit("b", "합계가 항상 0으로 나오는 문제", {"요금.py": "def 합계(값):\n    return sum(값)\n", "tests/test_요금.py": unit("요금", "합계", one="self.assertEqual(합계([1, 2]), 3)")})
    assert main(["mine", str(r.folder), "--repeats", "1", "--run-code"]) == 0
    t = load(tmp_path / "r-exam").tasks[0]
    assert "합계가 항상 0으로 나오는 문제" in t.prompt and not t.held_back
    assert t.data["run_files"] == ["tests/test_요금.py"]


def state(folder) -> dict[str, tuple]:
    return {p.as_posix(): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else b"") for p in sorted(folder.rglob("*"))}


def test_programs_named_in_the_git_settings_do_not_run_and_nothing_changes(tmp_path):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n", ".gitattributes": "* filter=f diff=f\n"})
    r.commit("b", "Make x two times bigger", {"a.py": "x = 2\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 2)")})
    program = tmp_path / "program.py"
    program.write_text(f"import pathlib, uuid\npathlib.Path({str(tmp_path)!r}, 'ran-' + uuid.uuid4().hex).touch()\n", encoding="utf-8")
    line = f'"{Path(sys.executable).as_posix()}" "{program.as_posix()}"'
    for key in ("core.fsmonitor", "core.pager", "core.sshCommand", "gpg.program", "diff.external", "diff.f.textconv", "filter.f.clean", "filter.f.smudge"):
        r.git("config", key, line)
    r.git("config", "log.showSignature", "true")
    (tmp_path / "hooks").mkdir()
    for hook in ("post-index-change", "reference-transaction", "post-commit"):
        (tmp_path / "hooks" / hook).write_text(f"#!/bin/sh\n{line}\n", encoding="utf-8", newline="\n")
        (tmp_path / "hooks" / hook).chmod(0o755)
    r.git("config", "core.hooksPath", (tmp_path / "hooks").as_posix())
    before = state(r.folder)
    assert main(["mine", str(r.folder)]) == 0
    assert main(["mine", str(r.folder), "--repeats", "1", "--run-code"]) == 0
    assert not list(tmp_path.glob("ran-*"))
    assert state(r.folder) == before


def test_from_a_folder_inside_the_repository(tmp_path, monkeypatch):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n", "docs/a.md": "a\n"})
    r.commit("b", "Make x two times bigger", {"a.py": "x = 2\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 2)")})
    monkeypatch.chdir(r.folder / "docs")
    assert main(["mine", "--repeats", "1", "--run-code"]) == 0
    assert load(tmp_path / "r-exam").tasks[0].data["source_lines"] == 2  # one line removed, one added


def test_names_that_lead_outside_are_left_out(tmp_path):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n"})
    repo = Repo(r.folder)
    obj = r.git("rev-parse", "HEAD:a.py")
    files = {name: ("100644", obj) for name in ("../out.py", "b/../../out.py", ".git/config", "ok/b.py")}
    assert repo.write(files, tmp_path / "new") == ["../out.py", "b/../../out.py", ".git/config"]
    assert not (tmp_path / "out.py").exists() and (tmp_path / "new/ok/b.py").is_file()


def test_partial_clone_is_refused_and_nothing_is_fetched(tmp_path, capsys):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 1)")})
    r.commit("b", "Make x two times bigger", {"a.py": "x = 2\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 2)")})
    r.git("config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", r.folder.as_uri(), str(clone)], check=True, capture_output=True)
    before = state(clone)
    assert main(["mine", str(clone)]) == 2
    assert "partial clone" in capsys.readouterr().err
    assert state(clone) == before


def test_subject_cannot_steer_the_terminal(tmp_path, capsys):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n"})
    r.commit("b", "Make x \x1b[31mtwo times bigger", {"a.py": "x = 2\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 2)")})
    assert main(["mine", str(r.folder)]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "two times bigger" in out


def test_looking_without_the_flag_ends_with_1_when_there_is_nothing(tmp_path, capsys):
    r = Made(tmp_path / "r")
    r.commit("a", "Start", {"a.py": "x = 1\n", "tests/test_a.py": unit("a", "x", x="self.assertEqual(x, 1)")})
    r.commit("b", "Describe x", {"README.md": "x is one\n"})
    assert main(["mine", str(r.folder)]) == 1
    assert "0 of 2 commits change source and tests together." in capsys.readouterr().out


def test_an_unknown_command_is_called_a_command(capsys):
    with pytest.raises(SystemExit) as e:
        main(["mien"])
    assert e.value.code == 2 and "argument command: invalid choice: 'mien'" in capsys.readouterr().err
