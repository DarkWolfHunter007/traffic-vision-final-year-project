"""Results sheet (PDF) for a run: per-approach indicators, charts and the congestion index.

Reads the tables the pipeline already wrote and draws them. It calculates nothing new except the
"same basis" table, which re-runs the indicator stage with stop-line counts so every approach
is counted the same way (left out when all are counted at the junction entry). Needs reportlab (uv add reportlab).
"""

from __future__ import annotations

import copy
import csv
from pathlib import Path

PAGE_NOTE = ("Values come from the pipeline output files of this run. The congestion index uses the "
              "formula in the congestion config; weights and bands are proposals until the guide approves them.")


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(v) -> float | None:
    try:
        return float(v) if str(v).strip() != "" else None
    except ValueError:
        return None


def _fmt(v, nd=1, na="n/a") -> str:
    x = _num(v)
    return na if x is None else f"{x:.{nd}f}"


def period(r: dict) -> str:
    """The minutes of the recording a row covers, e.g. "15 to 30 min"."""
    return f"{float(r['interval_start_s']) / 60:g} to {float(r['interval_end_s']) / 60:.3g} min"


def _vehicles(counts: list[dict], line_type: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in counts:
        if r["line_type"] == line_type:
            out[r["approach"]] = out.get(r["approach"], 0) + int(r["count"])
    return out


def same_basis_rows(run_dir: Path, indicators_cfg: Path, signal_log: Path, formula: Path) -> tuple[list[dict], list[str]]:
    """Indicator rows with stop-line counts for every approach, plus a warning for low stop-line counts."""
    from pattom.congestion import compute, load_formula
    from pattom.indicators import build, load_config
    from pattom.register import Register

    cfg = copy.deepcopy(load_config(indicators_cfg))
    cfg["volume_line_type"] = "stop_line"
    counts = [r for r in _read(run_dir / "interval_counts.csv") if r["line_type"] == "stop_line"]
    for name, a in cfg["approaches"].items():
        # volume_lines usually names entry lines, which are not used here; only the stop lines it names still apply.
        only = {r["line_name"] for r in counts} & set(a.pop("volume_lines", None) or [])
        if only:
            a["volume_lines"] = sorted(only)
            counts = [r for r in counts if r["approach"] != name or r["line_name"] in only]
    rows = build(run_dir, cfg, signal_log, Register.load())
    rows, _ = compute(rows, load_formula(formula))
    stop = _vehicles(counts, "stop_line")
    exits: dict[str, int] = {}
    for c in _read(run_dir / "crossings.csv"):
        if c["line_type"] == "exit":
            exits[c["approach"]] = exits.get(c["approach"], 0) + 1
    by_period: dict[tuple[str, float], int] = {}
    for c in counts:
        k = (c["approach"], float(c["interval_start_s"]))
        by_period[k] = by_period.get(k, 0) + int(c["count"])
    for r in rows:
        r["vehicles"] = by_period.get((r["approach"], float(r["interval_start_s"])), 0)
    warn = []
    for a in dict.fromkeys(r["approach"] for r in rows):
        if exits.get(a) and stop.get(a, 0) < 0.5 * exits[a]:
            warn.append(f"{a.capitalize()}: stop line counted {stop.get(a, 0)} vehicles but the exit line counted "
                        f"{exits[a]}, so its stop-line volume is probably too low.")
    return rows, warn


def build_pdf(index_csv: Path, indicators_cfg: Path, signal_log: Path, formula: Path, out: Path | None = None) -> Path:
    try:
        from reportlab.graphics.shapes import Drawing, Line, Rect, String
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("The results PDF needs reportlab. Run: uv add reportlab") from e

    run_dir = index_csv.parent
    rows = _read(index_csv)
    if not rows:
        raise ValueError(f"{index_csv} has no rows")
    slot = rows[0].get("slot", "")
    several = len({r["interval_start_s"] for r in rows}) > 1  # then every row and bar says which period it is
    out = out or run_dir / "results_report.pdf"
    ink, accent, mute, warn_c = colors.HexColor("#1d2624"), colors.HexColor("#1f6f78"), colors.HexColor("#5d6a67"), colors.HexColor("#9a5b00")
    ss = getSampleStyleSheet()
    h1, h2, body, small = ss["Title"], ss["Heading3"], ss["BodyText"], ss["BodyText"].clone("small", fontSize=8, textColor=mute)
    h1.fontSize, h1.alignment = 16, 0
    doc = SimpleDocTemplate(str(out), pagesize=landscape(A4), leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=8 * mm, bottomMargin=8 * mm, title=f"Junction results {slot}")
    story = [Paragraph(f"Junction results, slot {slot}", h1), Paragraph(PAGE_NOTE, small), Spacer(1, 2 * mm)]

    def table(data, widths=None):
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("TEXTCOLOR", (0, 0), (-1, 0), mute),
                               ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.lightgrey),
                               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return t

    def idx_cell(r):
        return f"{_fmt(r.get('congestion_index'), 2)} {r.get('congestion_band', '')}".strip() if _num(r.get("congestion_index")) is not None else "no index"

    # 1. Per approach, measured (volume line type of the indicators config)
    story.append(Paragraph("Per approach, measured", h2))
    head = ["Approach", "Period", "Volume PCU/h", "Capacity PCU/h", "V/C", "Stopped delay s", "Max queue m", "Green s", "Cycle s", "L m", "Index"]
    data = [head] + [[r["approach"].capitalize(), period(r), _fmt(r["volume_pcu_h"]), _fmt(r["capacity_pcu_h"]), _fmt(r["vc_ratio"], 2),
                      _fmt(r["mean_stopped_delay_s"]), _fmt(r["max_queue_length_m"]), _fmt(r["green_s"]), _fmt(r["cycle_s"]),
                      _fmt(r.get("queue_space_m")), idx_cell(r)] for r in rows]
    story += [table(data), Spacer(1, 2 * mm)]
    have = {r["approach"] for r in rows}
    missing = [a for a in ("north", "south", "east", "west") if a not in have]
    if missing:
        story.append(Paragraph(f"No row for {', '.join(m.capitalize() for m in missing)}: no counts on the volume line type "
                               f"set in the indicators config, so no V/C or index.", ParagraphStyle_warn(small, warn_c)))
    story.append(Spacer(1, 1 * mm))

    # 2. Charts
    def bars(title, items, vmax, unit, ref=None, caps=None, w=125 * mm, h=27 * mm):
        h = max(h, 16 + 12 * len(items))  # at least one line of text for each bar
        d = Drawing(w, h)
        d.add(String(0, h - 8, title, fontSize=9, fillColor=ink))
        n = max(len(items), 1)
        bh = (h - 16) / n
        x0 = 82 if several else 38
        bw, gap = w - x0 - 40, 8 if bh >= 18 else 3
        for i, (label, v) in enumerate(items):
            y = h - 16 - (i + 1) * bh + 2
            d.add(String(0, y + (3 if gap == 8 else 1.5), label, fontSize=8, fillColor=ink))
            if caps and caps[i] is not None:
                d.add(Rect(x0, y, bw * min(caps[i] / vmax, 1), bh - gap, fillColor=colors.HexColor("#d6e9eb"), strokeColor=accent, strokeWidth=0.5))
            if v is None:
                d.add(String(x0 + 3, y + 3, "no value", fontSize=7, fillColor=mute))
            else:
                d.add(Rect(x0, y, max(bw * min(v / vmax, 1), 1), bh - gap, fillColor=accent, strokeColor=None))
                d.add(String(x0 + bw + 3, y + (3 if gap == 8 else 1.5), f"{v:.2f}{unit}" if vmax <= 2 else f"{v:.1f}{unit}", fontSize=7.5, fillColor=ink))
        if ref is not None:
            xr = x0 + bw * ref / vmax
            d.add(Line(xr, 2, xr, h - 14, strokeColor=warn_c, strokeDashArray=[2, 2]))
        return d

    def items(key):
        return [(r["approach"].capitalize() + (f", {period(r)}" if several else ""), _num(r[key])) for r in rows]

    vols = items("volume_pcu_h")
    caps = [_num(r["capacity_pcu_h"]) for r in rows]
    vmax_v = max([v or 0 for _, v in vols] + [c or 0 for c in caps] + [1]) * 1.05
    grid = Table([[bars("Volume (dark) vs capacity (light), PCU/h", vols, vmax_v, "", caps=caps),
                   bars("V/C ratio (dashed line = 1.0, at capacity)", items("vc_ratio"), max(1.0, *[v or 0 for _, v in items("vc_ratio")]), "", ref=1.0)],
                  [bars("Mean stopped delay, s", items("mean_stopped_delay_s"), max([v or 0 for _, v in items("mean_stopped_delay_s")] + [1]) * 1.2, " s"),
                   bars("Max queue length, m", items("max_queue_length_m"), max([v or 0 for _, v in items("max_queue_length_m")] + [1]) * 1.2, " m")]])
    story += ([PageBreak()] if several else []) + [Paragraph("Volume against capacity, delay and queue", h2), grid, Spacer(1, 1 * mm)]

    # 3. Same basis (stop-line counts). Not needed when every road is already counted at the junction entry (D20).
    from pattom.indicators import load_config

    try:
        sb, warns = ([], []) if load_config(indicators_cfg).get("volume_line_type") == "entry" else \
            same_basis_rows(run_dir, indicators_cfg, signal_log, formula)
    except Exception as e:  # keep the sheet usable when the re-run cannot be done
        sb, warns = [], [f"Same-basis table not made: {e}"]
    if sb:
        story += ([PageBreak()] if several else []) + [Paragraph("Same basis for all roads (stop-line counts)", h2)]
        data = [["Approach", "Period", "Vehicles", "Volume PCU/h", "Capacity PCU/h", "V/C", "L m", "Index"]] + \
               [[r["approach"].capitalize(), period(r), str(r["vehicles"]), _fmt(r["volume_pcu_h"]), _fmt(r["capacity_pcu_h"]), _fmt(r["vc_ratio"], 2),
                 _fmt(r.get("queue_space_m")), idx_cell(r)] for r in sb]
        story.append(table(data))
    for w_ in warns:
        story.append(Paragraph(w_, ParagraphStyle_warn(small, warn_c)))
    doc.build(story)
    return out


def ParagraphStyle_warn(base, color):
    s = base.clone("warn")
    s.textColor = color
    return s
