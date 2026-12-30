"""Read commits and files straight from git's object store. Nothing is checked out and the repository is not changed."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .grader import without_git

# Settings in the repository that would make git start a program or change its output.
QUIET = ["core.fsmonitor=false", f"core.hooksPath={os.devnull}", "log.showSignature=false", "diff.relative=false", "color.ui=false", "protocol.allow=never"]


class GichulError(Exception):
    """A problem the user can solve. The text is shown without a traceback."""


@dataclass
class Commit:
    sha: str
    parents: list[str]
    date: str
    message: str

    @property
    def subject(self) -> str:
        """The first line, without characters that could steer a terminal or break a file that quotes it."""
        return "".join(ch if ch.isprintable() else " " for ch in self.message.split("\n")[0]).strip()[:100]


class Repo:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        if not self.path.is_dir():
            raise GichulError(f"There is no folder {path}.")
        self.top = Path(self.git("rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        self.path = self.top  # paths below are counted from the top folder
        try:
            self.git("rev-parse", "--verify", "-q", "HEAD")
        except GichulError:
            raise GichulError(f"{self.top} has no commits yet.") from None

    def git(self, *args: str, given: bytes | None = None) -> bytes:
        env = without_git(os.environ)
        # Without the second one, git would fetch what a partial clone lacks: over the network, and into the repository.
        env |= {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
        settings = [x for s in QUIET for x in ("-c", s)]
        try:
            p = subprocess.run(["git", *settings, "-C", str(self.path), *args], input=given if given is not None else b"", capture_output=True, env=env, check=False)
        except FileNotFoundError:
            raise GichulError("git was not found. Install it first.") from None
        if p.returncode:
            raise GichulError(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()}")
        return p.stdout

    def commits(self, limit: int, first_parent: bool, since: str | None) -> list[Commit]:
        """Newest first. Merges are included, so that the caller can say why they were passed over."""
        args = ["log", "--no-show-signature", f"--max-count={limit}", "-z", "--encoding=UTF-8", "--format=%H%n%P%n%cs%n%B"]
        args += ["--first-parent"] if first_parent else []
        if since and re.fullmatch(r"\d{4}-\d\d-\d\d", since):
            since += " 00:00:00"  # git would take the time of day from the clock
        args += [f"--since={since}"] if since else []
        out = []
        for text in self.git(*args, "HEAD", "--").decode("utf-8", "replace").split("\0"):
            if text.strip():
                sha, parents, date, message = text.split("\n", 3)
                out.append(Commit(sha, parents.split(), date, message.strip()))
        return out

    def changes(self, old: str, new: str) -> dict[str, str]:
        """Path to A, M, D or T. A rename shows as one file deleted and one added."""
        parts = self.git("diff-tree", "-r", "-z", "--no-renames", "--name-status", old, new).decode("utf-8", "surrogateescape").split("\0")
        return dict(zip(parts[1::2], (s[0] for s in parts[0:-1:2]), strict=True))

    def lines_changed(self, old: str, new: str, paths: list[str]) -> int:
        total = 0
        for row in self.git("--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", old, new, "--", *paths).decode("utf-8", "replace").splitlines():
            added, removed, _ = row.split("\t", 2)
            total += (int(added) + int(removed)) if added != "-" else 0
        return total

    def tree(self, sha: str) -> dict[str, tuple[str, str]]:
        """Path to (mode, object) for each file. Submodules have mode 160000."""
        out = {}
        for row in self.git("ls-tree", "-r", "-z", "--full-tree", sha).decode("utf-8", "surrogateescape").split("\0"):
            if row:
                info, path = row.split("\t", 1)
                mode, _, obj = info.split()
                out[path] = (mode, obj)
        return out

    def texts(self, files: dict[str, tuple[str, str]]) -> dict[str, str]:
        """Path to text, for ordinary files."""
        wanted = [(p, o) for p, (m, o) in files.items() if m.startswith("100")]
        return {p: blob.decode("utf-8", "replace") for (p, _), blob in zip(wanted, self._blobs([o for _, o in wanted]), strict=True)}

    def _blobs(self, objects: list[str]) -> list[bytes]:
        data = self.git("cat-file", "--batch", given="".join(f"{o}\n" for o in objects).encode()) if objects else b""
        out, at = [], 0
        for obj in objects:
            end = data.index(b"\n", at)
            if data[at:end].endswith(b" missing"):
                raise GichulError(f"The repository lacks the file {obj[:12]}. It may be a partial clone: gichul needs a full one.")
            size = int(data[at:end].split()[2])
            out.append(data[end + 1 : end + 1 + size])
            at = end + 2 + size
        return out

    def write(self, files: dict[str, tuple[str, str]], folder: Path) -> list[str]:
        """Write files with their exact committed bytes. Returns what was left out: submodules, and names and links that lead outside."""
        folder.mkdir(parents=True, exist_ok=True)
        wanted = [(p, m, o) for p, (m, o) in files.items() if m != "160000" and _safe_name(p)]
        left_out = [p for p, (m, _) in files.items() if m == "160000" or not _safe_name(p)]
        for (path, mode, _), blob in zip(wanted, self._blobs([o for _, _, o in wanted]), strict=True):
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "120000":
                if not _stays_inside(path, blob.decode("utf-8", "replace")):
                    left_out.append(path)
                    continue
                try:
                    target.symlink_to(blob.decode("utf-8"))
                    continue
                except (OSError, NotImplementedError):
                    pass  # no right to make links on this system: a plain file, as git does
            target.write_bytes(blob)
            if mode == "100755":
                target.chmod(0o755)
        return left_out


def _safe_name(path: str) -> bool:
    """git refuses to check out such names, but a repository made by hand can hold them."""
    if any(part.lower() in ("", ".", "..", ".git") for part in path.split("/")):
        return False
    return os.name != "nt" or re.search(r'[\\:*?"<>|]', path) is None


def _stays_inside(link: str, to: str) -> bool:
    if to.startswith("/") or ":" in to:
        return False
    depth = len(PurePosixPath(link).parts) - 1
    for part in to.split("/"):
        depth += -1 if part == ".." else 0 if part in ("", ".") else 1
        if depth < 0:
            return False
    return True
