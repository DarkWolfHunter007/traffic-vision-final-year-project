"""Signal timings read from the whole video (task T19, finish tracker 2.1).

This module builds the signal log for a whole prepared video, so a short hand log need not stand for
a whole recording. Each signal head is read in one of four ways, chosen in the reader config
(``configs/signal_reader.yaml``):

- ``lamps``: the head faces the camera. Its red, amber and green lamps are read from the pixels.
  Value type: measured.
- ``traffic``: the head cannot be seen. Its green is taken as the time its approach's vehicles
  cross a counting line in a continuous stream: the stop line, or a named line just inside the
  junction where vehicles creep over the stop line during red. Amber is not visible this way, so
  "green" here includes the amber. Value type: estimated.
- ``sequence``: neither works. The green starts when another head's green ends and stops with a
  third head's green, with offsets measured from a hand log. Value type: derived.
- ``fixed_cycle``: the head cannot be seen, but the lamps of another head show that the signal runs on a
  constant cycle. All cycles are laid over each other, and the green starts where this road's vehicles start
  to stream over its line, less the delay the visible head shows between its lamp and its own vehicles. The
  green ends when the next road starts (less the amber) or together with the visible head. A cycle that is not
  constant stops the run. The amber is taken from the visible head (an assumption). Value type: derived.

Outputs, in the run folder of the counts: ``signal_log_auto.csv`` (the columns of
``configs/signal_log.csv`` plus ``source``), ``signal_cycles.csv`` (one row per head and cycle),
``signal_summary.csv`` (mean, shortest, longest and spread per head) and ``signal_reader.run.json``.

Lamp thresholds are not fixed numbers: each lamp's threshold is chosen from its own brightness over
the whole video (Otsu's method), and a lamp whose on and off states do not separate stops the run.
The camera sways by a few pixels, so each lamp head is tracked: the head's picture in the first frame
is found again in every sampled frame (normalised cross-correlation) and the lamp boxes move with it.
A head may have only a green lamp (an arrow): it is then red whenever the arrow is dark.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, stdev
from typing import Any

import numpy as np
import yaml

from pattom import signals
from pattom.runmeta import RunMetadata, sha256_file

COLOURS = ("red", "amber", "green")
VALUE_TYPE = {"lamps": "measured", "traffic": "estimated", "sequence": "derived", "fixed_cycle": "derived"}


# --- config -------------------------------------------------------------------------------------

@dataclass
class ReaderConfig:
    sample_fps: float
    smooth_s: float
    min_state_s: float
    min_separation: float
    heads: dict[str, dict[str, Any]]
    sway_px: int = 0      # how far a head may move between two samples
    max_drift_px: int = 0  # how far a head may move in the whole video

    @classmethod
    def load(cls, path: Path) -> ReaderConfig:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        heads = data.get("heads") or {}
        if not heads:
            raise ValueError(f"{path}: no signal heads listed under 'heads'")
        for name, h in heads.items():
            src = (h or {}).get("source")
            if src not in VALUE_TYPE:
                raise ValueError(f"{path}: head {name}: source must be lamps, traffic, sequence or fixed_cycle, got {src!r}")
            if src == "lamps":
                lamps = h.get("lamps") or {}
                if "green" not in lamps:
                    raise ValueError(f"{path}: head {name}: lamps needs at least a green box")
                hb = h.get("head_box")
                if not hb or len(hb) != 4 or not (hb[0] < hb[2] and hb[1] < hb[3]):
                    raise ValueError(f"{path}: head {name}: head_box must be [x1, y1, x2, y2] around the whole head")
                for colour, box in lamps.items():
                    if colour not in COLOURS or len(box) != 4 or not (box[0] < box[2] and box[1] < box[3]):
                        raise ValueError(f"{path}: head {name}: lamp {colour} must be [x1, y1, x2, y2], got {box}")
                    if not (hb[0] <= box[0] and hb[1] <= box[1] and box[2] <= hb[2] and box[3] <= hb[3]):
                        raise ValueError(f"{path}: head {name}: lamp {colour} box must lie inside head_box")
            elif src == "traffic":
                for key in ("approach", "max_gap_s", "min_vehicles"):
                    if h.get(key) is None:
                        raise ValueError(f"{path}: head {name}: traffic source needs {key}")
            elif src == "fixed_cycle":
                for key in ("cycle_from", "cycle_line", "line", "max_cycle_misfit_s"):
                    if h.get(key) is None:
                        raise ValueError(f"{path}: head {name}: fixed_cycle source needs {key}")
                if (heads.get(h["cycle_from"]) or {}).get("source") != "lamps":
                    raise ValueError(f"{path}: head {name}: cycle_from must name a head read from its lamps")
                if bool(h.get("ends_when_starts")) == bool(h.get("ends_with")):
                    raise ValueError(f"{path}: head {name}: give either ends_when_starts or ends_with")
                if h.get("ends_with") and h["ends_with"] != h["cycle_from"]:
                    raise ValueError(f"{path}: head {name}: ends_with must be the head in cycle_from")
                if h.get("ends_when_starts") and (heads.get(h["ends_when_starts"]) or {}).get("source") != "fixed_cycle":
                    raise ValueError(f"{path}: head {name}: ends_when_starts must name another fixed_cycle head")
            else:
                for key in ("starts_after", "ends_with", "start_offset_s", "end_offset_s"):
                    if h.get(key) is None:
                        raise ValueError(f"{path}: head {name}: sequence source needs {key}")
        need = {"sample_fps", "smooth_s", "min_state_s", "min_separation", "sway_px", "max_drift_px"}
        if any(h["source"] == "lamps" for h in heads.values()):
            missing = sorted(k for k in need if data.get(k) is None)
            if missing:
                raise ValueError(f"{path}: lamp reading needs {', '.join(missing)}")
        return cls(float(data.get("sample_fps") or 0), float(data.get("smooth_s") or 0),
                   float(data.get("min_state_s") or 0), float(data.get("min_separation") or 0), heads,
                   int(data.get("sway_px") or 0), int(data.get("max_drift_px") or 0))


# --- lamps --------------------------------------------------------------------------------------

def colour_score(rgb: np.ndarray, colour: str) -> float:
    """How strongly a lamp box shows its own colour: mean excess of that colour over the others."""
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    if colour == "red":      # lit red reads pink-red: red far above green and blue
        ex = r - np.maximum(g, b)
    elif colour == "green":  # lit green reads blue-green: green above red
        ex = g - r
    else:                    # lit amber: red and green both above blue (a red lamp has green below blue)
        ex = np.minimum(r, g) - b
    return float(np.clip(ex, 0, None).mean())


def _gray(rgb: np.ndarray) -> np.ndarray:
    return rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)


def match_offset(region: np.ndarray, template: np.ndarray, margin: int, around: tuple[int, int],
                 radius: int) -> tuple[int, int, float]:
    """Where the template sits in the region, searched within radius of a previous offset.

    The template's place at offset (0, 0) is (margin, margin) in the region. Returns dx, dy and the
    normalised cross-correlation there (1 is a perfect match).
    """
    th, tw = template.shape
    t0 = template - template.mean()
    tn = float(np.sqrt((t0 ** 2).sum())) or 1.0
    ax, ay = around
    xs = range(max(-margin, ax - radius), min(margin, ax + radius) + 1)
    ys = range(max(-margin, ay - radius), min(margin, ay + radius) + 1)
    x0, y0 = margin + xs[0], margin + ys[0]
    patch = region[y0:y0 + len(ys) - 1 + th, x0:x0 + len(xs) - 1 + tw]
    win = np.lib.stride_tricks.sliding_window_view(patch, (th, tw))
    n = th * tw
    num = np.einsum("yxij,ij->yx", win, t0)
    sq = np.einsum("yxij,yxij->yx", win, win)
    mean_w = win.mean(axis=(2, 3))
    den = np.sqrt(np.maximum(sq - n * mean_w ** 2, 1e-6)) * tn
    ncc = num / den
    iy, ix = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
    return xs[ix], ys[iy], float(ncc[iy, ix])


def sample_heads(video: Path, heads: dict[str, dict[str, Any]], fps: float, sway_px: int,
                 max_drift_px: int) -> dict[str, dict[str, Any]]:
    """Per lamp head: colour score per sample and lamp, and how far the head moved. Sample k is at k / fps s."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg is not installed or not on PATH")
    names = list(heads)
    m = max_drift_px
    regions = []
    for n in names:
        x1, y1, x2, y2 = heads[n]["head_box"]
        regions.append((max(x1 - m, 0), max(y1 - m, 0), x2 + m, y2 + m))
    sizes = [(x2 - x1, y2 - y1) for x1, y1, x2, y2 in regions]
    hmax = max(h for _, h in sizes)
    if len(names) > 1:
        parts = [f"[0:v]fps={fps},format=rgb24,split={len(names)}" + "".join(f"[s{i}]" for i in range(len(names)))]
        for i, (x1, y1, x2, y2) in enumerate(regions):
            parts.append(f"[s{i}]crop={x2 - x1}:{y2 - y1}:{x1}:{y1},pad={x2 - x1}:{hmax}:0:0[c{i}]")
        parts.append("".join(f"[c{i}]" for i in range(len(names))) + f"hstack=inputs={len(names)}[out]")
    else:
        x1, y1, x2, y2 = regions[0]
        parts = [f"[0:v]fps={fps},format=rgb24,crop={x2 - x1}:{y2 - y1}:{x1}:{y1}[out]"]
    width = sum(w for w, _ in sizes)
    frame_bytes = width * hmax * 3  # crops are taken after conversion to RGB, so odd sizes stay exact
    proc = subprocess.Popen([ffmpeg, "-v", "error", "-i", str(video), "-filter_complex", ";".join(parts),
                             "-map", "[out]", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = {n: {"scores": {c: [] for c in heads[n]["lamps"]}, "dx": [], "dy": [], "match": []} for n in names}
    templates: dict[str, np.ndarray] = {}
    offset = {n: (0, 0) for n in names}
    assert proc.stdout is not None
    while len(buf := proc.stdout.read(frame_bytes)) == frame_bytes:
        img = np.frombuffer(buf, np.uint8).reshape(hmax, width, 3)
        x = 0
        for n, (w, h), (rx, ry, _, _) in zip(names, sizes, regions):
            reg = img[:h, x:x + w]
            x += w
            hx1, hy1, hx2, hy2 = heads[n]["head_box"]
            mx, my = hx1 - rx, hy1 - ry  # the head's place in the region at offset (0, 0)
            if n not in templates:
                templates[n] = _gray(reg[my:my + hy2 - hy1, mx:mx + hx2 - hx1])
                dx, dy, score = 0, 0, 1.0
            else:
                g = _gray(reg)
                mm = min(mx, my, g.shape[1] - mx - (hx2 - hx1), g.shape[0] - my - (hy2 - hy1))
                dx, dy, score = match_offset(g[my - mm:my + mm + hy2 - hy1, mx - mm:mx + mm + hx2 - hx1],
                                             templates[n], mm, offset[n], sway_px)
            offset[n] = (dx, dy)
            rec = out[n]
            rec["dx"].append(dx)
            rec["dy"].append(dy)
            rec["match"].append(score)
            for colour, (bx1, by1, bx2, by2) in heads[n]["lamps"].items():
                lamp = reg[by1 - ry + dy:by2 - ry + dy, bx1 - rx + dx:bx2 - rx + dx]
                rec["scores"][colour].append(colour_score(lamp, colour) if lamp.size else 0.0)
    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed while reading the lamps: {err.strip()[:400]}")
    if not templates:
        raise RuntimeError(f"no frames read from {video}")
    for rec in out.values():
        rec["scores"] = {c: np.array(v, np.float32) for c, v in rec["scores"].items()}
    return out


# The code that reads the lamps from the picture. Saved readings made by another version of it are not used.
LAMP_CODE = hashlib.sha256("".join(inspect.getsource(f) for f in (colour_score, _gray, match_offset, sample_heads)).encode("utf-8")).hexdigest()[:16]


def lamp_samples(video: Path, heads: dict[str, dict[str, Any]], cfg: ReaderConfig, store: Path | None) -> dict[str, dict[str, Any]]:
    """``sample_heads``, kept in ``store`` (lamp_samples.json). Decoding a whole video is slow and the lamps do not
    depend on the counts, so the readings are reused while the video, the lamp settings and the code that reads the
    lamps are the same."""
    st = Path(video).stat()
    key = {"video": str(Path(video).resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns, "fps": cfg.sample_fps,
           "sway_px": cfg.sway_px, "max_drift_px": cfg.max_drift_px, "code": LAMP_CODE,
           "heads": {n: {"head_box": h["head_box"], "lamps": h["lamps"]} for n, h in heads.items()}}
    if store is not None and store.is_file():
        saved = json.loads(store.read_text(encoding="utf-8"))
        if saved["key"] == key:
            for rec in saved["samples"].values():
                rec["scores"] = {c: np.array(v, np.float32) for c, v in rec["scores"].items()}
            return saved["samples"]
    out = sample_heads(video, heads, cfg.sample_fps, cfg.sway_px, cfg.max_drift_px)
    if store is not None:
        plain = {n: {"scores": {c: [float(x) for x in v] for c, v in r["scores"].items()}, "dx": [int(x) for x in r["dx"]],
                     "dy": [int(x) for x in r["dy"]], "match": [float(x) for x in r["match"]]} for n, r in out.items()}
        tmp = store.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": key, "samples": plain}), encoding="utf-8")
        tmp.replace(store)
    return out


def otsu(values: np.ndarray) -> tuple[float, float]:
    """Threshold between two groups of values and how well they separate (0 none, 1 perfectly)."""
    v = np.sort(values.astype(np.float64))
    total_var = v.var()
    if v.size < 2 or total_var == 0:
        return float(v[0]) if v.size else 0.0, 0.0
    best_t, best_between = float(v[0]), -1.0
    for t in np.unique(np.quantile(v, np.linspace(0.02, 0.98, 97))):
        lo, hi = v[v <= t], v[v > t]
        if lo.size == 0 or hi.size == 0:
            continue
        between = lo.size * hi.size / v.size**2 * (hi.mean() - lo.mean()) ** 2
        if between > best_between:
            best_t, best_between = float(t), between
    return best_t, float(best_between / total_var)


def lamp_states(scores: dict[str, np.ndarray], min_separation: float, head: str = "") -> tuple[list[str | None], dict]:
    """State per sample from the lamp scores. Green wins over amber; red with amber counts as red."""
    lit, info = {}, {}
    for colour, s in scores.items():
        thr, sep = otsu(s)
        info[colour] = {"threshold": round(thr, 2), "separation": round(sep, 3), "lit_share": round(float((s > thr).mean()), 3)}
        if sep < min_separation:
            raise ValueError(f"head {head}: the {colour} lamp's on and off do not separate (separation {sep:.2f} "
                             f"< {min_separation}). Check its box in the reader config.")
        lit[colour] = s > thr
    n = len(next(iter(scores.values())))
    has_red = "red" in lit
    out: list[str | None] = []
    for i in range(n):
        red_on = bool(lit["red"][i]) if has_red else False
        if lit["green"][i]:
            out.append("green")
        elif "amber" in lit and lit["amber"][i] and not red_on:
            out.append("amber")
        elif red_on or not has_red:  # an arrow head with no red lamp is red while its arrow is dark
            out.append("red")
        else:
            out.append(None)
    return out, info


def smooth(states: list[str | None], window: int) -> list[str | None]:
    """Majority vote over a centred window; unknown samples do not vote.
    On a tie the sample keeps its own state, or the earliest tied one if it is unknown,
    so the same video always gives the same change times."""
    half = max(window, 1) // 2
    out: list[str | None] = []
    for i in range(len(states)):
        votes = [s for s in states[max(0, i - half):i + half + 1] if s is not None]
        most = max((votes.count(s) for s in votes), default=0)
        tied = [s for s in votes if votes.count(s) == most]
        out.append((states[i] if states[i] in tied else tied[0]) if tied else None)
    return out


def states_to_changes(states: list[str | None], fps: float, min_state_s: float) -> list[tuple[float, str]]:
    """Change times from per-sample states. Short runs are noise; unknown gaps are split at the middle."""
    runs: list[list] = []  # [state, first index, last index]
    for i, s in enumerate(states):
        if runs and runs[-1][0] == s:
            runs[-1][2] = i
        else:
            runs.append([s, i, i])
    min_len = max(1, round(min_state_s * fps))
    changed = True
    while changed:  # absorb short known runs into their neighbours, shortest first
        changed = False
        short = [k for k, r in enumerate(runs) if r[0] is not None and r[2] - r[1] + 1 < min_len and len(runs) > 1]
        if short:
            k = min(short, key=lambda k: runs[k][2] - runs[k][1])
            runs[k][0] = runs[k - 1][0] if k > 0 else runs[k + 1][0]
            changed = True
        merged: list[list] = []
        for r in runs:
            if merged and merged[-1][0] == r[0]:
                merged[-1][2] = r[2]
            else:
                merged.append(r)
        runs = merged
    known = [r for r in runs if r[0] is not None]
    changes: list[tuple[float, str]] = []
    for prev, cur in zip([None, *known], known):
        if prev is None:
            if cur[1] > 0:  # the video starts in an unknown state: the first known state is not a change
                continue
            changes.append((0.0, cur[0]))
            continue
        if prev[0] == cur[0]:
            continue
        t = ((prev[2] + cur[1]) / 2) / fps  # middle of any unknown gap, or between two samples
        changes.append((round(t, 2), cur[0]))
    return changes


# --- traffic ------------------------------------------------------------------------------------

def traffic_greens(times: list[float], max_gap_s: float, min_vehicles: int, start_offset_s: float,
                   end_offset_s: float, video_end_s: float, min_red_s: float = 0.0,
                   min_green_s: float = 0.0) -> list[tuple[float, str]]:
    """Greens from crossing times: a stream of at least min_vehicles with gaps up to max_gap_s.

    Two streams closer than min_red_s are one green with a lull in traffic, not a red between them.
    After that, a stream shorter than min_green_s is a stray (a few vehicles slipping through), not a green.
    A stream that starts at the start of the video, or ends at its end, has no observed change there.
    """
    ts = sorted(times)
    bursts: list[list[float]] = []
    for t in ts:
        if bursts and t - bursts[-1][-1] <= max_gap_s:
            bursts[-1].append(t)
        else:
            bursts.append([t])
    kept: list[list[float]] = []
    for b in bursts:
        if len(b) < min_vehicles:
            continue
        if kept and b[0] - kept[-1][-1] < min_red_s:
            kept[-1] += b
        else:
            kept.append(b)
    kept = [b for b in kept if b[-1] - b[0] >= min_green_s]
    changes: list[tuple[float, str]] = []
    for b in kept:
        start, end = b[0] + start_offset_s, b[-1] + end_offset_s
        if b[0] > max_gap_s:
            changes.append((round(start, 2), "green"))
        if video_end_s - b[-1] > max_gap_s:
            changes.append((round(end, 2), "red"))
    out: list[tuple[float, str]] = []
    for t, s in sorted(changes):
        if out and out[-1][1] == s:
            continue
        out.append((t, s))
    return out


def green_ends(changes: list[tuple[float, str]]) -> list[float]:
    return [t for (t, s), (_, prev) in zip(changes[1:], changes) if prev == "green" and s != "green"]


def sequence_greens(after: list[tuple[float, str]], ends_with: list[tuple[float, str]],
                    start_offset_s: float, end_offset_s: float) -> list[tuple[float, str]]:
    """Green from the end of one head's green to the end of another head's next green."""
    out: list[tuple[float, str]] = []
    ends_b = green_ends(ends_with)
    for ta in green_ends(after):
        start = ta + start_offset_s
        nxt = [tb for tb in ends_b if tb > start]
        if not nxt:
            break
        end = nxt[0] + end_offset_s
        if end <= start or (out and start <= out[-1][0]):
            continue
        out += [(round(start, 2), "green"), (round(end, 2), "red")]
    return out


# --- fixed cycle --------------------------------------------------------------------------------

def fit_cycle(changes: list[tuple[float, str]], max_misfit_s: float, head: str) -> tuple[float, float, dict[str, float]]:
    """Cycle length, time of the first observed green, and the phases of amber and red, from a lamp head.
    Refused when any green starts more than max_misfit_s from the constant cycle."""
    starts = np.array([t for t, s in changes if s == "green" and t > 0])
    if len(starts) < 3:
        raise ValueError(f"head {head}: at least three greens are needed to show a constant cycle")
    k = np.round((starts - starts[0]) / np.median(np.diff(starts)))
    cycle, t0 = np.polyfit(k, starts, 1)
    misfit = float(np.abs(cycle * k + t0 - starts).max())
    if misfit > max_misfit_s:
        raise ValueError(f"head {head}: the cycle is not constant (a green starts {misfit:.1f} s off, limit {max_misfit_s} s), "
                         "so the other heads cannot be read as fixed_cycle; use traffic or sequence")
    after: dict[str, float] = {}
    for state in ("amber", "red"):
        p = [(t - t0) % cycle for t, s in changes if s == state and t > 0]
        if p:
            after[state] = float(np.median(p))
    return float(cycle), float(t0), {"misfit_s": round(misfit, 2), **after}


def stream_onset(phase: np.ndarray, cycle: float) -> float:
    """Phase at which a road's vehicles start to stream over its line: the first 1 s, after the quietest 15 s, that
    reaches half the rate of the busiest 5 s."""
    q = np.sort(np.concatenate([phase - cycle, phase, phase + cycle]))
    grid = np.arange(0, cycle, 0.1)

    def rate(x, w):
        return (np.searchsorted(q, x + w / 2) - np.searchsorted(q, x - w / 2)) / w

    quiet = grid[int(np.argmin(rate(grid, 15.0)))]
    x = quiet + grid
    return float(x[int(np.argmax(rate(x, 1.0) >= rate(grid, 5.0).max() / 2))] % cycle)


def fixed_cycle_greens(heads: dict[str, dict[str, Any]], log: dict[str, list[tuple[float, str]]],
                       times: dict[str, list[float]], video_end_s: float) -> tuple[dict[str, list[tuple[float, str]]], dict[str, Any]]:
    """Signal changes of the fixed_cycle heads. ``times`` holds the crossing times of every line they use."""
    start, fits, notes = {}, {}, {}
    rng = np.random.default_rng(0)
    for name, h in heads.items():
        cycle, t0, seen = fit_cycle(log[h["cycle_from"]], float(h["max_cycle_misfit_s"]), h["cycle_from"])
        if "amber" not in seen or "red" not in seen:
            raise ValueError(f"head {name}: {h['cycle_from']} shows no amber and red, so the end of the green is not known")

        def onset(line: str) -> tuple[float, float]:
            t = np.array(times[line])
            if len(t) < 30:
                raise ValueError(f"head {name}: line {line!r} has only {len(t)} crossings, too few to find the green")
            first, which = stream_onset((t - t0) % cycle, cycle), np.floor((t - t0) / cycle).astype(int)
            groups = [t[which == c] for c in np.unique(which)]
            again = [stream_onset((np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))]) - t0) % cycle, cycle)
                     for _ in range(100)]  # the same with cycles drawn at random: how sure the onset is
            return first, float(np.std((np.array(again) - first + cycle / 2) % cycle))

        (own, sd), (ref, ref_sd) = onset(h["line"]), onset(h["cycle_line"])
        delay = (ref + cycle / 2) % cycle - cycle / 2  # the visible head's vehicles after its lamp
        start[name], fits[name] = (own - delay) % cycle, (cycle, t0, seen)
        notes[name] = {"source": "fixed_cycle", "cycle_from": h["cycle_from"], "cycle_s": round(cycle, 3), "cycle_misfit_s": seen["misfit_s"],
                       "line": h["line"], "crossings": len(times[h["line"]]), "start_phase_s": round(start[name], 2),
                       "start_phase_sd_s": round(float(np.hypot(sd, ref_sd)), 2), "vehicles_after_lamp_s": round(delay, 2),
                       "ends": f"when {h['ends_when_starts']} starts" if h.get("ends_when_starts") else f"with {h['ends_with']}",
                       "note": f"amber {seen['red'] - seen['amber']:.1f} s assumed equal to head {h['cycle_from']}"}
    out: dict[str, list[tuple[float, str]]] = {}
    for name, h in heads.items():
        cycle, t0, seen = fits[name]
        amber = seen["red"] - seen["amber"]
        red = seen["red"] if h.get("ends_with") else start[h["ends_when_starts"]]
        length = (red - start[name]) % cycle
        if length <= amber:
            raise ValueError(f"head {name}: its green would last {length - amber:.1f} s; check the order of the heads")
        changes: list[tuple[float, str]] = []
        for k in range(int(np.floor(-t0 / cycle)) - 1, int(np.ceil((video_end_s - t0) / cycle)) + 1):
            g = t0 + k * cycle + start[name]
            changes += [(g, "green"), (g + length - amber, "amber"), (g + length, "red")]
        before = [s for t, s in changes if t <= 0]
        out[name] = [(0.0, before[-1])] + [(round(t, 2), s) for t, s in changes if 0 < round(t, 2) < video_end_s]
        notes[name]["green_s"], notes[name]["amber_s"] = round(length - amber, 2), round(amber, 2)
    return out, notes


# --- whole run ----------------------------------------------------------------------------------

def video_duration(video: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        raise RuntimeError("ffprobe is not installed or not on PATH")
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def read_crossings(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def traffic_times(rows: list[dict[str, str]], head: dict[str, Any], name: str = "") -> list[float]:
    """Crossing times that stand for one head's discharge.

    By default the approach's stop line. With `line`, that line only: vehicles that creep over
    the stop line during red make the stop line a poor sign of green, while a line just inside
    the junction is crossed only when the approach moves.
    """
    line = head.get("line")
    if line:
        if not any(r.get("line_name") == line for r in rows):
            names = sorted({r.get("line_name", "") for r in rows})
            raise ValueError(f"head {name}: line {line!r} has no crossings; lines in the file: {names}")
        picked = [r for r in rows if r.get("line_name") == line]
    else:
        picked = [r for r in rows if r.get("line_type") == "stop_line" and r.get("approach") == head["approach"]]
    moves = set(head.get("movements") or [])
    return [float(r["time_s"]) for r in picked if not moves or r.get("movement") in moves]


def read_signals(video: Path, crossings_csv: Path | None, cfg: ReaderConfig,
                 video_end_s: float, lamp_store: Path | None = None) -> tuple[dict[str, list[tuple[float, str]]], dict[str, Any]]:
    """Signal changes per head, and notes on how each was read."""
    log: dict[str, list[tuple[float, str]]] = {}
    notes: dict[str, Any] = {}
    lamp_heads = {n: h for n, h in cfg.heads.items() if h["source"] == "lamps"}
    if lamp_heads:
        sampled = lamp_samples(video, lamp_heads, cfg, lamp_store)
        window = max(1, round(cfg.smooth_s * cfg.sample_fps)) | 1
        for name, rec in sampled.items():
            raw, info = lamp_states(rec["scores"], cfg.min_separation, name)
            st = smooth(raw, window)
            log[name] = states_to_changes(st, cfg.sample_fps, cfg.min_state_s)
            match = np.array(rec["match"])
            notes[name] = {"source": "lamps", "lamps": info, "samples": len(raw),
                           "unknown_share": round(sum(s is None for s in st) / max(len(st), 1), 3),
                           "head_moved_px": {"dx_min": int(min(rec["dx"])), "dx_max": int(max(rec["dx"])),
                                             "dy_min": int(min(rec["dy"])), "dy_max": int(max(rec["dy"]))},
                           "weak_match_share": round(float((match < 0.5).mean()), 3)}
    traffic_heads = {n: h for n, h in cfg.heads.items() if h["source"] == "traffic"}
    if traffic_heads:
        if crossings_csv is None or not crossings_csv.is_file():
            raise ValueError("traffic-read heads need crossings.csv from the counting step")
        rows = read_crossings(crossings_csv)
        for name, h in traffic_heads.items():
            moves = set(h.get("movements") or [])
            times = traffic_times(rows, h, name)
            log[name] = traffic_greens(times, float(h["max_gap_s"]), int(h["min_vehicles"]),
                                       float(h.get("start_offset_s") or 0), float(h.get("end_offset_s") or 0), video_end_s,
                                       float(h.get("min_red_s") or 0), float(h.get("min_green_s") or 0))
            notes[name] = {"source": "traffic", "approach": h["approach"], "line": h.get("line") or "stop line",
                           "crossings": len(times),
                           "movements": sorted(moves) or "all", "note": "green includes amber; amber not seen"}
    fixed_heads = {n: h for n, h in cfg.heads.items() if h["source"] == "fixed_cycle"}
    if fixed_heads:
        if crossings_csv is None or not crossings_csv.is_file():
            raise ValueError("fixed_cycle heads need crossings.csv from the counting step")
        rows = read_crossings(crossings_csv)
        times = {ln: traffic_times(rows, {"line": ln}, name) for name, h in fixed_heads.items() for ln in (h["line"], h["cycle_line"])}
        greens, how = fixed_cycle_greens(fixed_heads, log, times, video_end_s)
        log.update(greens)
        notes.update(how)
    pending = {n: h for n, h in cfg.heads.items() if h["source"] == "sequence"}
    while pending:
        ready = [n for n, h in pending.items() if h["starts_after"] in log and h["ends_with"] in log]
        if not ready:
            raise ValueError(f"sequence heads refer to heads that are not read: {sorted(pending)}")
        for name in ready:
            h = pending.pop(name)
            log[name] = sequence_greens(log[h["starts_after"]], log[h["ends_with"]],
                                        float(h["start_offset_s"]), float(h["end_offset_s"]))
            notes[name] = {"source": "sequence", "starts_after": h["starts_after"], "ends_with": h["ends_with"],
                           "start_offset_s": h["start_offset_s"], "end_offset_s": h["end_offset_s"]}
    # A green already on when the video starts began earlier: leave it out, so no cycle or queue is measured from it.
    log = {n: ch[1:] if ch and ch[0] == (0.0, "green") else ch for n, ch in log.items()}
    return log, notes


def cycle_rows(log: dict[str, list[tuple[float, str]]], cfg: ReaderConfig) -> list[dict[str, Any]]:
    rows = []
    for head, changes in sorted(log.items()):
        src = cfg.heads[head]["source"]
        for k, c in enumerate(signals.cycles(changes, head), start=1):
            rows.append({"signal_head": head, "cycle": k, "start_s": round(c.start_s, 2), "end_s": round(c.end_s, 2),
                         "cycle_s": round(c.length_s, 2), "green_s": round(c.green_s, 2), "amber_s": round(c.amber_s, 2),
                         "red_s": round(c.red_s, 2), "source": src, "value_type": VALUE_TYPE[src]})
    return rows


def summary_rows(cycles: list[dict[str, Any]], cfg: ReaderConfig) -> list[dict[str, Any]]:
    out = []
    for head in sorted(cfg.heads):
        cs = [r for r in cycles if r["signal_head"] == head]
        src = cfg.heads[head]["source"]
        row: dict[str, Any] = {"signal_head": head, "source": src, "value_type": VALUE_TYPE[src], "cycles": len(cs)}
        for key in ("cycle_s", "green_s", "amber_s"):
            vals = [r[key] for r in cs]
            stem = key[:-2]
            row[f"mean_{key}"] = round(mean(vals), 2) if vals else None
            row[f"min_{key}"] = round(min(vals), 2) if vals else None
            row[f"max_{key}"] = round(max(vals), 2) if vals else None
            row[f"sd_{stem}_s"] = round(stdev(vals), 2) if len(vals) > 1 else None
        out.append(row)
    return out


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def run_signal_reader(video: Path, run_dir: Path, config_path: Path) -> Path:
    """Read the whole video's signal timings into run_dir/signal_log_auto.csv."""
    cfg = ReaderConfig.load(config_path)
    crossings = run_dir / "crossings.csv"
    end_s = video_duration(video)
    log, notes = read_signals(video, crossings if crossings.is_file() else None, cfg, end_s, run_dir / "lamp_samples.json")
    empty = [h for h, ch in log.items() if not ch]
    if empty:
        raise ValueError(f"no signal changes found for head(s) {', '.join(empty)}; check the reader config")
    out = run_dir / "signal_log_auto.csv"
    rows = [{"time_s": f"{t:.2f}", "signal_head": h, "state": s, "source": cfg.heads[h]["source"]}
            for h, ch in log.items() for t, s in ch]
    rows.sort(key=lambda r: (float(r["time_s"]), r["signal_head"]))
    _write_csv(out, rows, ["time_s", "signal_head", "state", "source"])
    signals.load_log(out)  # the same checks as a hand log
    cyc = cycle_rows(log, cfg)
    _write_csv(run_dir / "signal_cycles.csv", cyc, ["signal_head", "cycle", "start_s", "end_s", "cycle_s", "green_s",
                                                    "amber_s", "red_s", "source", "value_type"])
    summ = summary_rows(cyc, cfg)
    _write_csv(run_dir / "signal_summary.csv", summ, list(summ[0].keys()))
    slot = run_dir.parent.name
    RunMetadata(slot=slot, stage="F.signal_reader", video_file=str(video), video_sha256=sha256_file(video),
                parameters={"config": str(config_path), "config_sha256": sha256_file(config_path),
                            "crossings_sha256": sha256_file(crossings) if crossings.is_file() else None,
                            "video_end_s": round(end_s, 2), "heads": notes,
                            "sample_fps": cfg.sample_fps, "smooth_s": cfg.smooth_s, "min_state_s": cfg.min_state_s,
                            "sway_px": cfg.sway_px, "max_drift_px": cfg.max_drift_px},
                ).write(run_dir / "signal_reader.run.json")
    return out


# --- checking against a hand log and finding lamps -------------------------------------------------

def compare_logs(auto_csv: Path, manual_csv: Path, window_s: float = 10.0) -> list[dict[str, Any]]:
    """Each hand-logged change matched to the nearest automatic change of the same head and state."""
    auto, manual = signals.load_log(auto_csv), signals.load_log(manual_csv)
    rows = []
    for head, changes in sorted(manual.items()):
        for t, s in changes:
            cands = [ta for ta, sa in auto.get(head, []) if sa == s and abs(ta - t) <= window_s]
            ta = min(cands, key=lambda x: abs(x - t)) if cands else None
            rows.append({"signal_head": head, "state": s, "manual_s": t, "auto_s": ta,
                         "difference_s": round(ta - t, 2) if ta is not None else None})
    return rows


def write_comparison(auto_csv: Path, manual_csv: Path, window_s: float = 10.0) -> Path:
    rows = compare_logs(auto_csv, manual_csv, window_s)
    out = auto_csv.parent / "signal_check.csv"
    _write_csv(out, rows, ["signal_head", "state", "manual_s", "auto_s", "difference_s"])
    return out


def find_lamps(video: Path, manual_csv: Path, seconds: float, fps: float = 0.5, cell: int = 4,
               min_score: float = 0.6) -> dict[str, dict[str, list[int]]]:
    """Suggest lamp boxes for heads in a short hand log: places whose colour follows the logged state.

    A green lamp is lit while its head is logged green and dark otherwise; a red lamp the opposite.
    Only suggestions: check them on the picture before using them.
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg is not installed or not on PATH")
    log = signals.load_log(manual_csv)
    info = json.loads(subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-select_streams", "v:0",
                                      "-show_entries", "stream=width,height", "-of", "json", str(video)],
                                     capture_output=True, text=True, check=True).stdout)["streams"][0]
    w, h = int(info["width"]), int(info["height"])
    proc = subprocess.Popen([ffmpeg, "-v", "error", "-t", str(seconds), "-i", str(video), "-vf", f"fps={fps}",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    acc = {(hd, c, g): np.zeros((h // cell, w // cell), np.float32) for hd in log for c in ("red", "green") for g in (0, 1)}
    cnt = {(hd, g): 0 for hd in log for g in (0, 1)}
    k = 0
    assert proc.stdout is not None
    while len(buf := proc.stdout.read(w * h * 3)) == w * h * 3:
        a = np.frombuffer(buf, np.uint8).reshape(h, w, 3).astype(np.int16)
        r, g, b = a[..., 0], a[..., 1], a[..., 2]
        masks = {"red": (r > 170) & (r - g > 80) & (r - b > 60), "green": (g > 130) & (g - r > 40) & (b > 80)}
        masks = {c: m[:h // cell * cell, :w // cell * cell].reshape(h // cell, cell, w // cell, cell).any((1, 3))
                 for c, m in masks.items()}
        t = k / fps
        for hd, changes in log.items():
            s = signals.state_at(changes, t)
            if s is None:
                continue
            gi = int(s == "green")
            cnt[(hd, gi)] += 1
            for c in ("red", "green"):
                acc[(hd, c, gi)] += masks[c]
        k += 1
    proc.wait()
    out: dict[str, dict[str, list[int]]] = {}
    for hd in log:
        if not cnt[(hd, 0)] or not cnt[(hd, 1)]:
            continue
        for c in ("red", "green"):
            on = acc[(hd, c, 1)] / cnt[(hd, 1)]
            off = acc[(hd, c, 0)] / cnt[(hd, 0)]
            score = on - off if c == "green" else off - on
            ys, xs = np.where(score >= min_score)
            if xs.size:
                out.setdefault(hd, {})[c] = [int(xs.min() * cell), int(ys.min() * cell),
                                             int((xs.max() + 1) * cell), int((ys.max() + 1) * cell)]
    return out
