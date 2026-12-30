# gichul

Turn the history of your own repository into an exam for coding agents.

Public benchmarks say how an agent does on other people's code. When researchers built SWE-bench style datasets from many more repositories, they found different issue texts, more complex fixes and up to 40% lower agent success rates ([arXiv 2503.07701](https://arxiv.org/abs/2503.07701)). And an exam only counts if the answers are out of reach: in SWE-bench Verified, agents were seen running `git log --all` and reading the commit that fixes the very problem they were given ([SWE-bench issue 465](https://github.com/SWE-bench/SWE-bench/issues/465)).

gichul (기출, Korean for questions from past exams) takes commits that changed source and tests together. It goes back to the state before each one, hides the new tests, and asks an agent to make the change again.

```text
haiku: 4 of 6 runs passed on 3 tasks

task      passed  cost     time  subject
b5ea2487  0/2     $0.0032  15s   fix (says too little)
1fc0b3a1  2/2     $0.0024  9s    Round prices (gives the answer away)
4736cc3a  2/2     $0.0023  9s    Allow a discount in percent

pass rate   67% (95% interval 21% to 94% for other tasks like these)
cost        $0.0159 in all
agent time  66s in all
not run     4 of 7 tasks in the exam: 78432cf6, 2138bbf5, 4e935d94, 22f20842
```

This is a real run on an invented repository. The first two tasks are ones that gichul holds back by default, because of the reason in brackets. They were named on the command line here to see what happens.

[한국어 안내](https://github.com/hyeonjoong/gichul/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/gichul/blob/main/docs/planning.ko.md)

## Start

```bash
pip install git+https://github.com/hyeonjoong/gichul
```

See which commits could become tasks. This runs nothing and writes nothing:

```bash
gichul mine path/to/repo
```

The exit code is 0 if it found commits that could become tasks, 1 if it found none, and 2 for an error.

Mining, running and grading execute the tests of the repository, old versions included, on your machine and with your rights. If you trust that code, say so with `--run-code`:

```bash
gichul mine path/to/repo --run-code
```

```bash
gichul list path/to/repo-exam
```

```bash
gichul run path/to/repo-exam --runs 2 --max-cost 2 --run-code
```

The exam is written next to the repository as `repo-exam`. The tests need a Python that has pytest and the packages of the project: gichul takes the active environment, or the `.venv` of the repository when mining, or the Python it runs in. `run` and `grade` do not know the repository: if its `.venv` is not active, name it with `--python path/to/repo/.venv/bin/python`. To try it without a repository of your own, `python examples/make_repo.py calendar-demo` in a copy of this repository writes a small one.

## Commands

- `mine` makes the exam. `--want 20` sets how many tasks to stop at, `--since 2026-06-01` skips older commits, `--first-parent` takes each merge as one change. `--rejected` on `list` shows every commit that was passed over and why.
- `list` shows the tasks, their size and the warnings about their text.
- `run` lets an agent take the exam. Start the same command again to continue. `--name` keeps several sets of runs apart. `--jobs`, `--timeout`, `--max-time` and `--max-cost` set limits.
- `grade EXAM TASK FOLDER` grades a folder that you or an agent worked in by other means.
- `report` prints pass rate, cost and time, `--json` the numbers.
- `export` writes the exam as tasks for [gyeonjugi](https://github.com/hyeonjoong/gyeonjugi), which compares two agent setups and says whether the difference is more than luck:

```bash
gichul export repo-exam --out compare --variant "small=--model haiku" --variant "large=--model sonnet"
```

pytest and unittest are detected. Any other command can be given, `{files}` stands for the test files of the task:

```bash
gichul mine path/to/repo --test "npx vitest run {files}" --run-code
```

The default agent is `claude -p` with your personal settings left out and file edits allowed. In one check with Claude Code 2.1.340 it could run simple commands inside its folder, such as `git log` and `cp`, but not Python, and it could not read a file outside. Another agent:

```bash
gichul run repo-exam --name mine --agent "my-agent --quiet {prompt}" --run-code
```

The prompt is passed as one argument, or on standard input if there is no `{prompt}`. No shell is involved. The agent starts in the folder of the task, so give files among its arguments with their full path. Cost is read from the JSON that `claude -p` prints. Other agents get pass rate and time only.

## How a task is made

1. The commit must change source code and at least one test. Merges are passed over, since their commits are looked at one by one.
2. The hidden tests are run without the change and with it, three times each, every time in a fresh copy. They must fail each time without it and pass each time with it. This drops tests that already pass, flaky tests, and tests that need something this machine does not have.
3. The task text is the commit message without trailers, references to issues and links to the change. A bare number within a sentence, such as "retry #3", stays. Issue texts are added from a file: `gh issue list --state all --limit 1000 --json number,title,body > issues.json`, then `--issues issues.json`.
4. If the tests use new functions, classes, parameters, fields or constants that the message does not spell out, their declarations are added. So are names that a changed `__init__.py` passes on. Otherwise a correct solution with another name would fail. This works for Python.
5. A text that contains a line of the solution is held back, and so is one of fewer than three words. Edit `tasks/ID/prompt.md` and the task is used. Texts that seem to tell how to do it are only marked.
6. The agent's folder holds the files as they were, with one new commit called "start". There is no other history. New tests, test data and data files named in the tests are kept elsewhere.

For grading, the agent's work is copied, all test files in it are replaced with the real ones, and the tests are run. Tests, `conftest.py` or `pytest.ini` that the agent wrote have no effect. With pytest and unittest, at least as many tests must pass as with the real change, so skipping or deselecting them does not help. Before a run costs money, every task is checked on your machine with the real change.

The interval counts tasks and not runs, because two runs of one task say less than runs of two tasks. It is wide with few tasks, and that is the honest width.

## What was tested

- Automated tests on invented repositories with a merge, a renamed test, tests that already pass, a flaky test, a test that needs new data files, a test that never passes, a message that contains the solution and a message that says only "fix". Pretend agents that empty the tests, plant a `conftest.py` or `unittest.py`, or end the test process early do not pass. Neither do solutions that make some of the tests skip, or deselect them in `pyproject.toml`.
- One real trial with Claude Haiku on the repository from `examples/make_repo.py`: five tasks, two runs each, 10 of 10 passed for 3 cents. The interval is 57% to 100%. These tasks are too easy to tell agents apart.
- The second real trial is the one shown above. The task that says only "fix" failed both times: the agent guessed at another problem. The task with the solution in its text passed both times. With two runs each this is an illustration and not a measurement.
- An exported exam was read by gyeonjugi, and its `check` command accepted all five tasks. No agents were compared.

## Limits

- A temporary copy is not a sandbox. The agent and the tests can reach the rest of your disk. An agent that may run shell commands could find the original repository, the exam or an installed later version of your package. Use a container if that matters.
- Old commits are tested with the packages you have today. Commits that need other versions are passed over, so the exam leans towards recent ones. Nothing is installed for you.
- Only the test files of the commit are run. An agent that breaks something else is not caught, unless your `--test` command has no `{files}` and runs everything.
- The code of the agent runs in the same process as the tests. Code written on purpose to print a false test summary would pass. The changes of every run are in `results/NAME/logs`.
- For test commands other than pytest and unittest only the exit code counts. The same goes for pytest if the settings of the project make it so quiet that it prints no summary.
- Three tries do not find every flaky test.
- The warnings about the text are simple rules. Read the prompts before you trust a result. A message can also ask for less than the tests check, or name a hidden test.
- If the repository is public, the model may have seen the solution in training. `--since` helps.
- Every task holds a full copy of the files, so large repositories make large exams. The exam contains your code: share it only as widely as the repository.
- Submodules are left out. Tested on macOS with Claude Code and Python tests. Other languages and agents were not tried.

## Similar tools

A search in December 2026 found two tools close to this one. [codeprobe](https://github.com/sjarmak/codeprobe) mines tasks from merged changes, runs agents in containers and compares setups, and covers more languages and kinds of task. [RepoAgentBench](https://pypi.org/project/repoagentbench/) turns merged GitHub pull requests into tasks with an environment for each. By its description it puts the new tests into the starting folder, where the agent can read them. In neither description did we find repeated runs to drop flaky tests, a check of the task text for the solution, or removal of git history. Only the descriptions were read, not the code. [SWE-smith](https://arxiv.org/abs/2504.21798) and [SWE-rebench](https://arxiv.org/abs/2505.20411) build large datasets for training and public evaluation.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest -n 2
```

The tool uses only the Python standard library, version 3.11 or later, and git. MIT license.
