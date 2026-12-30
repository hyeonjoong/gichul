"""The exam on disk, the text of each task, and the warnings about that text.

exam/
  exam.json              test command, tasks in order, commits that were passed over and why
  tasks/ID/task.json     facts about the commit
  tasks/ID/prompt.md     what the agent is told; meant to be edited
  tasks/ID/start/        all files before the change, without git history
  tasks/ID/hidden/       the tests of the change
  tasks/ID/solution/     the source files of the change, used to check that the exam works on this machine
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .grader import files_in
from .repo import GichulError

FORMAT = 1
CODE = set(
    ".py .pyx .js .mjs .cjs .ts .tsx .jsx .go .rs .java .kt .kts .scala .c .cc .cpp .cxx .h .hh .hpp .m .swift .rb .php .cs .fs .vb .lua .pl .pm .r .jl .ex .exs .erl .clj .hs .ml .sh .bash .sql .dart .vue .svelte .html .css .zig".split()
)
DESCRIPTION, NAMES = "## Description", "## Names that must exist"
VAGUE_WORDS = 3
TRAILER = re.compile(r"(?:signed-off-by|co-authored-by|reviewed-by|tested-by|acked-by|reported-by|change-id|cc|git-svn-id|claude-session):\s.*|\W{0,9}generated with:?\s.*(?:claude|https?://).*", re.I)
MERGE = re.compile(r"Merge (?:pull request #\d|(?:remote-tracking )?(?:branch|branches|tag) ['\"])")
REFERENCE = re.compile(r"#([1-9]\d{0,8})\b")
KEYWORD = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?|see):?[ ]{1,3}"
ONE = rf"(?:{KEYWORD})?(?:\b[\w.-]{{1,60}}/[\w.-]{{1,60}})?#[1-9]\d{{0,8}}\b"
REFERENCES = re.compile(rf"{ONE}(?:(?:,|,?[ ]and)?[ ]{{1,3}}{ONE}){{0,50}}", re.I)
LINK = re.compile(r"https?://\S{1,200}/(?:pull|pulls|commit|commits|merge_requests|compare)/\S{1,200}", re.I)
HOW = re.compile(r"\binstead of\b|\breplac(?:e|es|ed|ing)\b.{1,80}\b(?:with|by)\b|\bchang(?:e|es|ed|ing)\b.{1,80}\bto\b|\bby (?:adding|using|calling|replacing|changing|removing|checking)\b|\b(?:off by one|off-by-one)\b", re.I)


def is_code(path: str) -> bool:
    return Path(path).suffix.lower() in CODE


# ---- the task text


def issue_numbers(message: str) -> list[int]:
    return list(dict.fromkeys(int(m[1]) for m in REFERENCE.finditer(message)))


def _without(m: re.Match) -> str:
    """Drop a reference to an issue. A bare number within a sentence stays: it may be a colour, or "retry #3"."""
    before, after = m.string[: m.start()], m.string[m.end() :]
    refers = re.match(KEYWORD, m[0], re.I) or not re.search(r"\w", before) or (before.endswith("(") and after.startswith(")"))
    return "" if refers else m[0]


def clean_message(message: str) -> str:
    """The commit message without trailers, references to issues and links to the change itself."""
    lines = []
    for line in message.splitlines():
        if MERGE.match(line) or TRAILER.fullmatch(line.strip()) or line.startswith("(cherry picked from"):
            continue
        new = LINK.sub("", REFERENCES.sub(_without, line))
        if new != line:
            new = re.sub(r"\([ ]{0,9}\)|[ ]{1,9}(?=[.,;:]?$)", "", new).rstrip()
            new = re.sub(r"^[ ]{0,9}[:,;][ ]{0,9}", "", new)
            if not re.search(r"\w", new) or new.strip(" .:").lower() in ("see", "see also", "refs", "from", "via"):
                continue
        lines.append(new)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _signatures(text: str, passes_on: bool = False) -> dict[str, tuple[str, set[str]]]:
    """Name to (declaration, parameter names) for functions, classes, methods, constants and fields of a Python file, and for what an __init__.py passes on."""
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return {}
    out: dict[str, tuple[str, set[str]]] = {}

    def visit(nodes, owner: str) -> None:
        for n in nodes:
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                a = n.args
                names = {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x}
                kind = "async def" if isinstance(n, ast.AsyncFunctionDef) else "def"
                out[owner + n.name] = (f"{kind} {n.name}({ast.unparse(a)})" + (f" -> {ast.unparse(n.returns)}" if n.returns else ""), names)
            elif isinstance(n, ast.ClassDef):
                bases = ", ".join(ast.unparse(b) for b in n.bases)
                out[owner + n.name] = (f"class {n.name}" + (f"({bases})" if bases else ""), set())
                visit(n.body, f"{owner}{n.name}.")
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        out[owner + t.id] = (t.id, set())
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                # A default in a class is part of how the class is called, as in a function. The value of a constant could be the answer.
                default = f" = {ast.unparse(n.value)}" if owner and n.value else ""
                out[owner + n.target.id] = (f"{n.target.id}: {ast.unparse(n.annotation)}{default}", set())
            elif isinstance(n, ast.ImportFrom) and passes_on and not owner:
                for x in n.names:
                    out[x.asname or x.name] = (x.asname or x.name, set())

    visit(body, "")
    return out


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) is not None


def _spelled_out(word: str, message: str) -> bool:
    """Whether the message gives a name as code: in backticks, before a bracket or equals sign, or with an underscore in it."""
    return re.search(rf"`[^`\n]*(?<!\w){re.escape(word)}(?!\w)[^`\n]*`|(?<!\w){re.escape(word)}[(=]", message) is not None or ("_" in word and _has(word, message))


def needed_names(old: dict[str, str], new: dict[str, str], tests: str, message: str) -> list[str]:
    """Declarations the tests rely on and the message does not spell out. Without them a correct solution could still fail.

    `old` and `new` map the changed source files to their text. Python only.
    """
    out = []
    for path, text in new.items():
        if not path.endswith(".py"):
            continue
        passes_on = path.rpartition("/")[2] == "__init__.py"
        before = _signatures(old.get(path, ""), passes_on)
        for name, (line, params) in _signatures(text, passes_on).items():
            word = name.rpartition(".")[2]
            seen = name.split(".")[-2] if word == "__init__" else word
            if not _has(seen, tests) or word.startswith("_") and word != "__init__" and not _has(word, tests):
                continue
            if name in before:
                wanted = any(not _spelled_out(p, message) for p in params - before[name][1])
            else:
                wanted = word == "__init__" or path not in old or not _spelled_out(word, message)
            if wanted:
                owner = name.rpartition(".")[0]
                out.append(f"- `{line}`" + (f" in class `{owner}`" if owner else "") + f" in `{path}`")
    return out


def write_prompt(message: str, issues: list[tuple[int, str, str]], names: list[str], command: list[str]) -> str:
    shown = " ".join("python" if c == "{python}" else c for c in command if c != "{files}")
    parts = [
        "The code in this folder needs the change described below. Make the change in the source files.",
        f"Tests that you cannot see will check the result. They are run with `{shown}`.",
        f"{DESCRIPTION}\n\n{message}",
    ]
    parts += [f"### Issue: {title}\n\n{body}".strip() for _, title, body in issues]
    if names:
        parts.append(f"{NAMES}\n\nThe tests use these names as written:\n\n" + "\n".join(names))
    return "\n\n".join(parts) + "\n"


# ---- warnings


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _codelike(line: str) -> bool:
    return re.search(r"[=\[\]{}<>+*%]|\(.*\)|\w\.\w|^(return|raise|del|yield)\b", line) is not None


def given_away(prompt: str, added: list[str], before: str) -> list[str]:
    """Lines of the solution that stand in the prompt, and code in backticks that only the solution contains."""
    text = _flat(prompt.partition(NAMES)[0])
    found = []
    for line in added:
        s = line.strip()
        if len(_flat(s)) >= 10 and _codelike(s) and not re.match(r"(#|//|/\*|\*|\"\"\"|'''|(async )?def |class |import |from )", s) and _flat(s).rstrip(":;,{") in text:
            found.append(s)
    solution, old = _flat("\n".join(added)), _flat(before)
    for piece in re.findall(r"`([^`\n]{4,})`", prompt.partition(NAMES)[0]):
        flat = _flat(piece)
        if re.search(r"[=+*/%<>\[\]-]|\(.+\)", piece) and len(flat) >= 6 and flat in solution and flat not in old and not any(flat in _flat(f) for f in found):
            found.append(piece)
    return list(dict.fromkeys(found))


@dataclass
class Task:
    id: str
    folder: Path
    data: dict
    prompt: str
    leaks: list[str] = field(default_factory=list)
    vague: bool = False
    how: bool = False

    @property
    def held_back(self) -> str:
        """Why the task is left out until its prompt is edited, or an empty string."""
        return "gives the answer away" if self.leaks else "says too little" if self.vague else ""

    @property
    def notes(self) -> list[str]:
        return [n for n in (self.held_back, "tells how" if self.how else "", "names added" if NAMES in self.prompt else "") if n]


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def judge(task: Task) -> Task:
    """Read the warnings off the prompt as it is now, so that editing prompt.md is enough to clear them."""
    added, before = [], []
    for name in files_in(task.folder / "solution"):
        if is_code(name):
            old = _read(task.folder / "start" / name)
            known = {line.strip() for line in old.splitlines()}
            added += [line for line in _read(task.folder / "solution" / name).splitlines() if line.strip() not in known]
            before.append(old)
    task.leaks = given_away(task.prompt, added, "\n".join(before))
    description = task.prompt.partition(DESCRIPTION)[2].partition(NAMES)[0] or task.prompt
    task.vague = len(re.findall(r"[^\W\d_]{2,}|[^\W\d_](?=\s)", description)) < VAGUE_WORDS
    task.how = not task.leaks and HOW.search(description) is not None
    return task


@dataclass
class Exam:
    folder: Path
    command: list[str]
    extra: list[str]
    test_timeout: float
    tasks: list[Task]
    rejected: list[dict]


def load(folder: str | Path) -> Exam:
    folder = Path(folder).resolve()
    if not (folder / "exam.json").is_file():
        raise GichulError(f"There is no exam in {folder}. Make one with: gichul mine REPOSITORY --out {folder.name}")
    try:
        d = json.loads((folder / "exam.json").read_text(encoding="utf-8"))
        if d["format"] != FORMAT:
            raise GichulError(f"This exam has format {d['format']}, and this version of gichul reads format {FORMAT}.")
        tasks = []
        for i in d["tasks"]:
            where = folder / "tasks" / i
            tasks.append(judge(Task(i, where, json.loads((where / "task.json").read_text(encoding="utf-8")), (where / "prompt.md").read_text(encoding="utf-8"))))
        return Exam(folder, d["command"], d["extra"], d["test_timeout"], tasks, d["rejected"])
    except (ValueError, KeyError, TypeError, OSError) as e:
        raise GichulError(f"The exam in {folder} is damaged: {type(e).__name__} {e}") from e


def choose(exam: Exam, ids: list[str], everything: bool) -> list[Task]:
    """The tasks asked for. Tasks whose text needs work are left out unless they are named or everything is wanted."""
    if ids:
        out = []
        for i in ids:
            found = [t for t in exam.tasks if t.id.startswith(i)]
            if len(found) != 1:
                raise GichulError(f"{i} fits {len(found)} tasks. See: gichul list {exam.folder.name}")
            out += [t for t in found if t not in out]
        return out
    out = [t for t in exam.tasks if everything or not t.held_back]
    if not out:
        raise GichulError("There is no task ready to use. Edit the prompt.md of a task that is held back, or take them as they are with --all.")
    return out
