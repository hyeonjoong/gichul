"""Write a small invented repository to try gichul on: a booking calendar with seven commits.

    python examples/make_repo.py calendar-demo
    gichul mine calendar-demo --run-code
"""

import os
import subprocess
import sys
from pathlib import Path

START = '''"""Times are minutes after midnight. A slot is a pair (start, end)."""


def parse_time(text):
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def format_time(minutes):
    return f"{minutes // 60}:{minutes % 60}"


def overlaps(a, b):
    return a[0] <= b[1] and b[0] <= a[1]
'''
PAD = START.replace("{minutes // 60}:{minutes % 60}", "{minutes // 60:02d}:{minutes % 60:02d}")
TOUCH = PAD.replace("a[0] <= b[1] and b[0] <= a[1]", "a[0] < b[1] and b[0] < a[1]")
PARSE = TOUCH.replace(
    '''    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)
''',
    '''    text = text.strip().lower()
    half = text[-2:] if text[-2:] in ("am", "pm") else ""
    hours, _, minutes = text.removesuffix(half).strip().partition(":")
    hours, minutes = int(hours), int(minutes or 0)
    if half:
        if not 1 <= hours <= 12:
            raise ValueError(f"not a time: {text}")
        hours = hours % 12 + (12 if half == "pm" else 0)
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"not a time: {text}")
    return hours * 60 + minutes
''',
)
MERGE = PARSE + '''

def merge(slots):
    out = []
    for start, end in sorted(slots):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out
'''
GAPS = MERGE + '''

def gaps(slots, day, at_least=1):
    out, free_from = [], day[0]
    for start, end in merge(slots) + [(day[1], day[1])]:
        start = min(start, day[1])
        if start - free_from >= at_least:
            out.append((free_from, start))
        free_from = max(free_from, end)
    return out
'''
IMPORT = "import pytest\n\nfrom booking import {}\n\n\n"

COMMITS = [
    ("Start of the booking calendar", {"booking.py": START, "tests/test_time.py": "from booking import parse_time\n\n\ndef test_parse():\n    assert parse_time('09:30') == 570\n"}),
    ("Times are written with two digits, such as 09:05", {"booking.py": PAD, "tests/test_format.py": "from booking import format_time\n\n\ndef test_two_digits():\n    assert format_time(545) == '09:05'\n    assert format_time(0) == '00:00'\n"}),
    (
        "Slots that only touch do not overlap\n\nA meeting until 10:00 and one from 10:00 can both be booked.",
        {"booking.py": TOUCH, "tests/test_overlap.py": "from booking import overlaps\n\n\ndef test_touching():\n    assert not overlaps((540, 600), (600, 660))\n    assert not overlaps((600, 660), (540, 600))\n    assert overlaps((540, 601), (600, 660))\n"},
    ),
    ("Say how to use the calendar", {"README.md": "Times are minutes after midnight.\n"}),
    (
        "Accept 12 hour times\n\nPeople type 9am, 2:15 pm or 12 AM. 24 hour times still work. Anything that is not a time of day raises ValueError.",
        {
            "booking.py": PARSE,
            "tests/test_time.py": IMPORT.format("parse_time")
            + "@pytest.mark.parametrize('text, minutes', [('09:30', 570), ('9am', 540), ('2:15 pm', 855), ('12 AM', 0), ('12pm', 720), ('23:59', 1439)])\ndef test_parse(text, minutes):\n    assert parse_time(text) == minutes\n\n\n"
            + "@pytest.mark.parametrize('text', ['24:00', '9:60', '13pm', '0am', 'noon', ''])\ndef test_not_a_time(text):\n    with pytest.raises(ValueError):\n        parse_time(text)\n",
        },
    ),
    (
        "Add merge for slots that overlap or touch",
        {"booking.py": MERGE, "tests/test_merge.py": "from booking import merge\n\n\ndef test_merge():\n    assert merge([(600, 660), (540, 600), (700, 710), (610, 620)]) == [(540, 660), (700, 710)]\n    assert merge([]) == []\n"},
    ),
    (
        "Find the free time in a day\n\nGiven the booked slots and the opening hours, list the gaps. Short gaps can be left out.",
        {
            "booking.py": GAPS,
            "tests/test_gaps.py": "from booking import gaps\n\n\ndef test_gaps():\n    assert gaps([(600, 660), (630, 720)], (540, 1080)) == [(540, 600), (720, 1080)]\n    assert gaps([], (540, 1080)) == [(540, 1080)]\n\n\n"
            + "def test_booked_outside_hours():\n    assert gaps([(500, 560), (1000, 1200), (1300, 1400)], (540, 1080)) == [(560, 1000)]\n\n\ndef test_short_gaps():\n    assert gaps([(550, 600), (615, 1080)], (540, 1080), at_least=15) == [(600, 615)]\n",
        },
    ),
]


def main() -> int:
    if len(sys.argv) != 2 or Path(sys.argv[1]).exists():
        print("Give the name of a folder that does not exist yet.", file=sys.stderr)
        return 2
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True)

    def git(*args: str, day: int = 1) -> None:
        env = os.environ | {"GIT_AUTHOR_DATE": f"2026-05-{day:02d}T09:00:00+0000", "GIT_COMMITTER_DATE": f"2026-05-{day:02d}T09:00:00+0000"}
        subprocess.run(["git", "-c", "user.name=Example", "-c", "user.email=dev@example.org", "-c", "commit.gpgsign=false", *args], cwd=folder, env=env, check=True)

    git("init", "-q", "-b", "main")
    for day, (message, files) in enumerate(COMMITS, 1):
        for name, text in files.items():
            (folder / name).parent.mkdir(exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8", newline="\n")
        git("add", "-A")
        git("commit", "-q", "-m", message, day=day)
    print(f"{len(COMMITS)} commits written to {folder}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
