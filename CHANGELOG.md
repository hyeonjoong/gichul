# Changelog

## 0.1.3 (2026-12-30)

- Only a test changed: its fake agent wrote the line ends of the machine, so the test of the saved changes failed on Windows. The tool itself works as before.

## 0.1.2 (2026-12-30)

- `gichul mine REPO` without `--run-code`, the first step in the README, ended with exit code 2 although it had done its work. It is now 0 if commits were found that could become tasks, and 1 if there are none. `run` and `grade` without `--run-code` still end with 2, because they did not do what was asked.
- The message for an unknown command said "argument do". It now says "argument command".

## 0.1.1 (2026-12-30)

Exams made with 0.1.0 keep their old task texts. Make them again to get the corrections to the text. Exams that use cargo must be made again.

- Task texts could withhold names that the tests need: constants and dataclass fields with a type, class attributes such as enum members, and names passed on by an `__init__.py`. A correct solution could fail. They are now listed.
- Task texts could lose words of the commit message: numbers such as `#336699` or "retry #3" within a sentence, and lines that begin with "Merge tag", "cc" or "Generated with" but are ordinary text.
- With cargo, a solution could fail for having fewer examples in its documentation than the real change. Now only the exit code counts, as the README says.
- A file that the agent made unreadable ended the whole run, and the result of that paid run was lost.
- `--agent ./my-agent` was not found, because the agent starts in another folder.
- `--since 2026-06-01` left out commits made on that day before the present time of day.
- A repository without commits gets a clear message.
- README: the exam is written next to the repository, and the commands now show that path.

## 0.1.0 (2026-12-30)

First release: mining of commits that change source and tests together, repeated checks before and after the change, task texts with warnings, hidden tests, starting folders without history, resumable runs with time and cost limits, grading, a report with an interval over tasks, and export to gyeonjugi.
