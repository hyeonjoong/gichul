"""Write the exam as a gyeonjugi comparison, so that two agent setups can be tested against each other on it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import grader
from .exam import Exam, Task

HEAD = """# Made by gichul. Start with: gyeonjugi check
# `check` and `run` execute the code of the repository this exam was made from.
runs = 5
jobs = 2
timeout = "10m"
# max_cost_usd = 5.0
"""


def quote(text: str) -> str:
    """A TOML basic string. JSON escapes are valid TOML apart from DEL and pairs for characters above U+FFFF."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def to_gyeonjugi(exam: Exam, tasks: list[Task], out: Path, variants: list[tuple[str, list[str]]]) -> None:
    out.mkdir(parents=True)
    parts = [HEAD]
    for name, args in variants:
        parts.append(f"[[variant]]\nname = {quote(name)}\nargs = [{', '.join(map(quote, args))}]\n")
    for t in tasks:
        start, checks = out / "tasks" / t.id / "start", out / "tasks" / t.id / "check"
        shutil.copytree(t.folder / "start", start, symlinks=True)
        shutil.copytree(t.folder / "hidden", checks / ".gichul" / "hidden", symlinks=True)
        (checks / ".gichul" / "start").mkdir()
        grader.copy_into(t.folder / "start", [n for n in grader.files_in(t.folder / "start") if grader.is_test(n, exam.extra)], checks / ".gichul" / "start")
        data = {"command": exam.command, "extra": exam.extra, "run_files": t.data["run_files"], "remove": t.data["remove"], "timeout": exam.test_timeout, "proof": t.data["proof"], "count": t.data["count"]}
        (checks / ".gichul" / "task.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        shutil.copyfile(grader.__file__, checks / "gichul_check.py")
        # -P keeps files the agent wrote, such as a json.py, from being loaded by the check itself.
        parts.append(f'[[task]]\nname = "{t.id}"  # {t.data["subject"]}\nstart = "tasks/{t.id}/start"\ncheck_files = "tasks/{t.id}/check"\ncheck = ["{{python}}", "-P", "gichul_check.py"]\nprompt = {quote(t.prompt)}\n')
    (out / "gyeonjugi.toml").write_text("\n".join(parts), encoding="utf-8")
