"""Check automated counts against manual counts from playback (PLAN validation, T17).

Manual counts file (CSV, typed while watching the prepared video):

    interval_start_s,interval_end_s,line_name,class,count
    0,60,N_arrival,car,14

The check matches it with interval_counts.csv on interval, line and class and
reports the error per line and class, per line, and in total. The manual count is the
reference; nothing is adjusted. A line is compared only over the times it was counted
by hand, and an empty count stops the check, so "not counted" is never read as zero.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

FIELDS = ["line_name", "class", "manual", "automatic", "difference", "error_pct"]


def _sum(rows, key_fields):
    out = defaultdict(int)
    for r in rows:
        out[tuple(r[k] for k in key_fields)] += int(float(r["count"]))
    return out


def compare(manual_csv: Path, counts_csv: Path, out_csv: Path | None = None) -> Path:
    with open(manual_csv, newline="", encoding="utf-8") as f:
        manual = list(csv.DictReader(f))
    with open(counts_csv, newline="", encoding="utf-8") as f:
        auto = list(csv.DictReader(f))
    windows = defaultdict(set)  # line -> the times it was counted by hand
    for r in manual:
        windows[r["line_name"]].add((float(r["interval_start_s"]), float(r["interval_end_s"])))
    if not windows:
        raise ValueError(f"{manual_csv}: no manual counts")
    empty = [f"{r['line_name']} {r['class']}" for r in manual if not str(r["count"]).strip()]
    if empty:
        raise ValueError(f"{manual_csv}: no count typed for {', '.join(empty)} (type 0 if you saw none)")
    auto_in = [r for r in auto if any(a <= float(r["interval_start_s"]) and float(r["interval_end_s"]) <= b + 1e-6
                                      for a, b in windows.get(r["line_name"], ()))]
    m = _sum(manual, ("line_name", "class"))
    a = _sum(auto_in, ("line_name", "class"))

    def row(line, cls, mv, av):
        return {"line_name": line, "class": cls, "manual": mv, "automatic": av, "difference": av - mv,
                "error_pct": round(100 * (av - mv) / mv, 1) if mv else ""}

    rows, keys = [], sorted(set(m) | set(a))
    for line in sorted({k[0] for k in keys}):
        mine = [k for k in keys if k[0] == line]
        rows += [row(*k, m.get(k, 0), a.get(k, 0)) for k in mine]
        rows.append(row(line, "ALL", sum(m.get(k, 0) for k in mine), sum(a.get(k, 0) for k in mine)))
    rows.append(row("ALL", "ALL", sum(m.values()), sum(a.values())))
    out = out_csv or Path(counts_csv).with_name("count_check.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    return out
