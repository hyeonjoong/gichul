"""Pass rate with an interval, cost and time for each named set of runs."""

from __future__ import annotations

import math
from statistics import fmean

from .exam import Exam
from .runner import read_records


def wilson(rate: float, n: int) -> tuple[float, float]:
    """95% Wilson score interval for a proportion seen on n independent things."""
    z = 1.959964
    mid, half, scale = rate + z * z / (2 * n), z * math.sqrt(rate * (1 - rate) / n + z * z / (4 * n * n)), 1 + z * z / n
    return max(0.0, (mid - half) / scale), min(1.0, (mid + half) / scale)


def summarize(exam: Exam, name: str) -> dict:
    """The pass rate is the mean over tasks. The interval counts tasks and not runs: runs of one task are not independent."""
    records = read_records(exam.folder / "results" / name)
    rows = []
    for t in exam.tasks:
        mine = {r["rep"]: r for r in records if r["task"] == t.id and r["status"] != "error"}.values()
        if mine:
            costs = [r["cost"] for r in mine if r["cost"] is not None]
            rows.append(
                {
                    "task": t.id,
                    "subject": t.data["subject"],
                    "passed": sum(r["status"] == "pass" for r in mine),
                    "runs": len(mine),
                    "cost": fmean(costs) if costs else None,
                    "seconds": fmean(r["seconds"] for r in mine),
                    "warning": t.held_back,
                }
            )
    out = {"name": name, "tasks": rows, "without_runs": [t.id for t in exam.tasks if t.id not in {r["task"] for r in rows}], "errors": sum(r["status"] == "error" for r in records)}
    if rows:
        rate = fmean(r["passed"] / r["runs"] for r in rows)
        costs = [r["cost"] for r in records if r["cost"] is not None]
        out |= {"pass_rate": rate, "interval": wilson(rate, len(rows)), "passed": sum(r["passed"] for r in rows), "runs": sum(r["runs"] for r in rows)}
        out |= {"total_cost": sum(costs) if costs else None, "cost_unknown": sum(r["cost"] is None for r in records), "total_seconds": sum(r["seconds"] for r in records)}
    return out


def table(rows: list[list[str]]) -> str:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in rows)


def as_text(s: dict) -> str:
    if not s["tasks"]:
        return f"{s['name']}: no finished runs yet" + (f", {s['errors']} errors" if s["errors"] else "")
    rows = [["task", "passed", "cost", "time", "subject"]]
    for r in s["tasks"]:
        rows.append([r["task"], f"{r['passed']}/{r['runs']}", "-" if r["cost"] is None else f"${r['cost']:.4f}", f"{r['seconds']:.0f}s", r["subject"][:60] + (f" ({r['warning']})" if r["warning"] else "")])
    low, high = s["interval"]
    n = len(s["tasks"])
    out = [f"{s['name']}: {s['passed']} of {s['runs']} runs passed on {n} task{'s' * (n != 1)}", "", table(rows), ""]
    out.append(f"pass rate   {s['pass_rate']:.0%} (95% interval {low:.0%} to {high:.0%} for other tasks like these)")
    if s["total_cost"] is not None:
        out.append(f"cost        ${s['total_cost']:.4f} in all" + (f", {s['cost_unknown']} runs did not report theirs" if s["cost_unknown"] else ""))
    out.append(f"agent time  {s['total_seconds']:.0f}s in all")
    if s["errors"]:
        out.append(f"errors      {s['errors']} runs in which the agent could not work, not counted as failures")
    if s["without_runs"]:
        out.append(f"not run     {len(s['without_runs'])} of {n + len(s['without_runs'])} tasks in the exam: {', '.join(s['without_runs'][:6])}{' and more' if len(s['without_runs']) > 6 else ''}")
    return "\n".join(out)
