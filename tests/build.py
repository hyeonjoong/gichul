"""Invented repositories with commits of every awkward kind."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class Made:
    def __init__(self, folder: Path):
        self.folder, self.n, self.ids = folder, 0, {}
        folder.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        day = f"2026-03-{self.n + 1:02d}T10:00:00+0000"
        env |= {"GIT_AUTHOR_DATE": day, "GIT_COMMITTER_DATE": day, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        who = ["-c", "user.name=Example", "-c", "user.email=dev@example.org", "-c", "core.autocrlf=false"]
        p = subprocess.run(["git", *who, *args], cwd=self.folder, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
        return p.stdout.strip()

    def commit(self, label: str, message: str, files: dict[str, str | None]) -> str:
        """Write files (None deletes) and commit them. Returns the short id."""
        for name, text in files.items():
            p = self.folder / name
            if text is None:
                p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.mark(label)

    def mark(self, label: str) -> str:
        self.n += 1
        self.ids[label] = self.git("rev-parse", "HEAD")[:8]
        return self.ids[label]


CART = """def total(prices):
    result = 0
    for p in prices:
        result = p
    return result
"""
CART_FIXED = CART.replace("result = p\n", "result += p\n")
CART_DISCOUNT = CART_FIXED.replace("def total(prices):", "def total(prices, discount=0):").replace("return result", "return result * (100 - discount) / 100")
UNIT = "import unittest\nfrom {module} import {name}\n\n\nclass T(unittest.TestCase):\n{body}"


def unit(module: str, name: str, **cases: str) -> str:
    return UNIT.format(module=module, name=name, body="\n".join(f"    def test_{k}(self):\n        {v}\n" for k, v in cases.items()))


def tricky(folder: Path) -> Made:
    """A unittest project. The label of each commit says what is special about it."""
    r = Made(folder)
    r.commit("first", "Start of the shop", {"cart.py": CART, "tests/__init__.py": "", "tests/test_cart.py": unit("cart", "total", empty="self.assertEqual(total([]), 0)")})
    r.commit("good", "fix: the total only counts the last price (#12)\n\nA cart with 2 and 3 should cost 5.\n\nCo-authored-by: Someone <someone@example.org>", {"cart.py": CART_FIXED, "tests/test_cart.py": unit("cart", "total", empty="self.assertEqual(total([]), 0)", two="self.assertEqual(total([2, 3]), 5)")})
    r.commit("docs", "Explain the cart", {"README.md": "A shop.\n"})
    r.commit("tests-only", "More tests for the cart", {"tests/test_more.py": unit("cart", "total", one="self.assertEqual(total([4]), 4)")})
    r.commit("already-passes", "Tidy the cart", {"cart.py": CART_FIXED.replace("result", "amount"), "tests/test_tidy.py": unit("cart", "total", three="self.assertEqual(total([1, 1, 1]), 3)")})
    r.commit("new-parameter", "Allow a discount in percent", {"cart.py": CART_DISCOUNT.replace("result", "amount"), "tests/test_discount.py": unit("cart", "total", tenth="self.assertEqual(total([100], discount=10), 90)")})
    r.commit("leak", "Round prices\n\nUse this in money.py:\n\n    return round(value + 1e-9, 2)\n", {"money.py": "def rounded(value):\n    return round(value + 1e-9, 2)\n", "tests/test_money.py": unit("money", "rounded", half="self.assertEqual(rounded(1.005), 1.01)")})
    r.commit("vague", "fix", {"money.py": "def rounded(value):\n    if value is None:\n        return 0\n    return round(value + 1e-9, 2)\n", "tests/test_money.py": unit("money", "rounded", none="self.assertEqual(rounded(None), 0)")})
    flaky = "import os\nimport unittest\nfrom pathlib import Path\n\nfrom stock import left\n\nMARK = Path(os.environ['GICHUL_FLAKY'])\n\n\nclass T(unittest.TestCase):\n    def test_left(self):\n        n = len(MARK.read_text()) if MARK.exists() else 0\n        MARK.write_text('x' * (n + 1))\n        self.assertEqual(left(3, 1), 2)\n        self.assertNotEqual(n, 1)\n"
    r.commit("flaky", "Count what is left in stock", {"stock.py": "def left(have, sold):\n    return have - sold\n", "tests/test_stock.py": flaky})
    r.commit("remove-flaky", "Drop the shaky test", {"tests/test_stock.py": None})
    fixture = "import json\nimport unittest\nfrom pathlib import Path\n\nfrom orders import names\n\nHERE = Path(__file__).parent\n\n\nclass T(unittest.TestCase):\n    def test_names(self):\n        self.assertEqual(names(json.loads((HERE / 'data' / 'orders.json').read_text())), ['pen'])\n        self.assertEqual(names(json.loads((HERE.parent / 'samples' / 'none.json').read_text())), [])\n"
    r.commit("fixture", "List the names in an order file", {"orders.py": "def names(orders):\n    return [o['name'] for o in orders]\n", "tests/test_orders.py": fixture, "tests/data/orders.json": '[{"name": "pen"}]\n', "samples/none.json": "[]\n"})
    r.commit("renamed", "Names in an order are sorted and listed once", {"orders.py": "def names(orders):\n    return sorted({o['name'] for o in orders})\n", "tests/test_orders.py": None, "tests/test_order_names.py": unit("orders", "names", once="self.assertEqual(names([{'name': 'b'}, {'name': 'a'}, {'name': 'b'}]), ['a', 'b'])")})
    r.commit("broken", "Speak to the printer", {"printer.py": "def ready():\n    return True\n", "tests/test_printer.py": unit("printer", "ready", ready="self.fail('no printer here')")})
    r.commit("remove-broken", "Drop the printer test", {"tests/test_printer.py": None})
    r.git("checkout", "-q", "-b", "side")
    r.commit("branch", "Prices may be given as text such as 2.50", {"money.py": "def rounded(value):\n    if value is None:\n        return 0\n    return round(float(value) + 1e-9, 2)\n", "tests/test_money.py": unit("money", "rounded", text="self.assertEqual(rounded('2.50'), 2.5)")})
    r.git("checkout", "-q", "main")
    r.commit("main-moves", "Say more in the readme", {"README.md": "A small shop.\n"})
    r.git("merge", "-q", "--no-ff", "side", "-m", "Merge pull request #30 from example/side\n\nPrices may be given as text")
    r.mark("merge")
    return r
