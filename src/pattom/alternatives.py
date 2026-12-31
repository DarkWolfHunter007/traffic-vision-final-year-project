"""I Alternatives, J pre-SUMO scoring, K multi-criteria evaluation (FR-17 to FR-19).

Order (D4): problems -> alternatives -> scoring -> MCE -> selection; SUMO
results never feed back (D1). The existing plan is taken from the observed
cycles; the alternatives are written by the user in configs/alternatives.yaml.

Pre-SUMO scoring uses only registered formulas: capacity g x s / c (SP 41 p. 75)
under each fixed-time plan gives V/C per approach. SP 41 has no delay formula:
delay needs ``delay_method: hcm2000`` and its constants in the register (T28);
without them delay and the emission change are written out as gaps. An actuated
plan is approximated as a fixed plan re-timed for every interval's flows with
the SP 41 formulas, inside its shortest and longest greens. Adaptive plans are
not scored; that limit is written out, not hidden (ARCHITECTURE section 8).

The MCE weights, directions, scales, the treatment of a criterion that is
equal for every alternative, and the sensitivity step are the user's (O13).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

import yaml

from pattom.capacity import fixed_time_cycle, green_split
from pattom.register import Register, SourceGap
from pattom.stages import group_starts, timeline
from pattom.tables import num, read_csv, require, write_csv, write_meta
from pattom.values import ValueType

CONTROLS = ("fixed", "actuated", "adaptive")
NOTE_FIELDS = ("problem_addressed", "expected_effect", "safety_note", "cost_note", "land_note", "feasibility_note")
CRITERIA = ("congestion", "emission", "safety", "cost", "land")


# --- I: alternatives ------------------------------------------------------------

CYCLE_FIELDS = ["signal_head", "phase_group", "cycle_start_s", "cycle_s", "green_s", "amber_s", "red_s", "value_type",
                "source"]
SOURCE_TYPES = {"": ValueType.MEASURED.value, "lamps": ValueType.MEASURED.value, "traffic": ValueType.ESTIMATED.value,
                "sequence": ValueType.DERIVED.value, "fixed_cycle": ValueType.DERIVED.value}


def write_cycles(signal_log: Path, head_groups: dict[str, str], out_dir: Path) -> Path:
    """Complete signal cycles from the signal log. A log from the signal reader says how each head was read, and
    that decides the value type; a hand log is measured from the footage."""
    from pattom.signals import cycles, load_log

    log = load_log(signal_log)
    missing = sorted(set(log) - set(head_groups))
    if missing:
        raise ValueError(f"head_groups has no phase group for signal head(s) {missing}")
    source = {r["signal_head"].strip(): r.get("source") or "" for r in read_csv(signal_log)}
    rows = [{"signal_head": h, "phase_group": head_groups[h], "cycle_start_s": c.start_s, "cycle_s": round(c.length_s, 2),
             "green_s": c.green_s, "amber_s": c.amber_s, "red_s": c.red_s,
             "value_type": SOURCE_TYPES[source[h]], "source": source[h]}
            for h, changes in sorted(log.items()) for c in cycles(changes, h)]
    return write_csv(Path(out_dir) / "signal_cycles.csv", CYCLE_FIELDS, rows)


def _saturation(row: dict[str, str]) -> float:
    """Saturation flow of an approach row: the stored value, or s = capacity x c / g (SP 41 p. 75)."""
    if row.get("saturation_flow_pcu_h"):
        return float(row["saturation_flow_pcu_h"])
    return float(row["capacity_pcu_h"]) * float(row["cycle_s"]) / float(row["green_s"])


def existing_plan(cycles_csv: Path, amber_from: str | None = None) -> dict[str, Any]:
    """The observed plan: mean cycle, and each phase group's mean start, green and amber (derived).

    A head whose lamps cannot be seen has no amber in the log. ``amber_from`` names a head with a measured amber;
    the others then take that amber (an assumption, listed in the plan). A green read from traffic already includes
    the amber, so there it is taken off the green."""
    cycles = read_csv(cycles_csv)
    if not cycles:
        raise ValueError("no complete signal cycles; read the phases first (signal-phases)")
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for c in cycles:
        groups[c["phase_group"] or c["signal_head"]].append(c)
    m = lambda cs, k: mean(float(c[k]) for c in cs)
    notes, amber = [], None
    if amber_from:
        ref = [c for c in cycles if c["signal_head"] == amber_from]
        if not ref or m(ref, "amber_s") <= 0:
            raise ValueError(f"amber_from: head {amber_from!r} has no amber in the signal log")
        amber = m(ref, "amber_s")
    # The cycle comes from the heads read from their lamps, when there are any: they are the most exact.
    measured = [c for c in cycles if c["value_type"] == ValueType.MEASURED.value] or cycles
    cycle = m(measured, "cycle_s")
    reference = measured[0]["phase_group"] or measured[0]["signal_head"]
    starts = group_starts({g: [float(c["cycle_start_s"]) for c in cs] for g, cs in groups.items()}, cycle, reference)
    plan = {}
    for g, cs in sorted(groups.items()):
        by_head = defaultdict(list)
        for c in cs:
            by_head[c["signal_head"]].append(c)
        greens = {h: m(x, "green_s") for h, x in by_head.items()}
        if max(greens.values()) - min(greens.values()) > 2:
            notes.append(f"phase group {g} averages heads with different greens ("
                         + ", ".join(f"{h} {v:.1f} s" for h, v in sorted(greens.items())) + "); give each its own group")
        green, amb = m(cs, "green_s"), m(cs, "amber_s")
        if amber is not None and amb == 0:
            amb = amber
            if any(c.get("source") == "traffic" for c in cs):
                green -= amber
            notes.append(f"{g}: amber not visible, assumed equal to head {amber_from} ({amber:.1f} s)")
        plan[g] = {"start_s": starts[g], "green_s": round(green, 2), "amber_s": round(amb, 2), "n_cycles": len(cs)}
    return {"id": "existing", "description": "Existing plan as observed in the footage", "control": "fixed",
            "plan": {"cycle_s": round(cycle, 2), "groups": plan}, "notes": notes, "value_type": ValueType.DERIVED.value}


def load_alternatives(path: Path) -> list[dict[str, Any]]:
    spec = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    alts = spec.get("alternatives") or []
    seen = set()
    for a in alts:
        for k in ("id", "description", "control", "problem_addressed"):
            if not a.get(k):
                raise ValueError(f"alternative {a.get('id', '?')}: missing {k}")
        if a["id"] in seen or a["id"] == "existing":
            raise ValueError(f"alternative id {a['id']!r} is used twice or reserved")
        seen.add(a["id"])
        if a["control"] not in CONTROLS:
            raise ValueError(f"alternative {a['id']}: control must be one of {CONTROLS}")
        if a["control"] == "fixed":
            if a.get("stages"):
                if a.get("plan"):
                    raise ValueError(f"alternative {a['id']}: give stages or plan, not both")
                a["plan"] = timeline(a["stages"])
            plan = a.get("plan") or {}
            if not plan.get("cycle_s") or not plan.get("groups"):
                raise ValueError(f"alternative {a['id']}: a fixed plan needs cycle_s and groups with green_s, amber_s")
            for g, v in plan["groups"].items():
                if "green_s" not in v or "amber_s" not in v:
                    raise ValueError(f"alternative {a['id']}, group {g}: green_s and amber_s are needed")
    return alts


def build_alternatives(cycles_csv: Path, problems_csv: Path, alternatives_yaml: Path, slot: str, out_dir: Path) -> Path:
    alts = load_alternatives(alternatives_yaml)
    spec = yaml.safe_load(Path(alternatives_yaml).read_text(encoding="utf-8")) or {}
    existing = existing_plan(cycles_csv, spec.get("existing_amber_from"))
    known = {p["problem"] for p in read_csv(problems_csv)}
    warnings = []
    if len(alts) < 2:
        warnings.append("fewer than two alternatives besides the existing plan (PLAN P6 asks for at least two)")
    for a in alts:
        if known and a["problem_addressed"] not in known:
            warnings.append(f"{a['id']}: problem_addressed {a['problem_addressed']!r} is not in problems.csv")
    warnings += existing["notes"]
    out = Path(out_dir) / "alternatives.json"
    out.write_text(json.dumps({"slot": slot, "existing": existing, "alternatives": alts,
                               "warnings": warnings}, indent=2) + "\n", encoding="utf-8")
    write_meta(Path(out_dir) / "alternatives.run.json", "I.alternatives", slot,
               {"signal_cycles": cycles_csv, "problems": problems_csv, "alternatives": alternatives_yaml},
               {"n_alternatives": len(alts), "warnings": warnings})
    return out


def sp41_fixed_plan(capacity_csv: Path, approach_groups: dict[str, str], all_red_s: float,
                    register: Register | None = None) -> dict[str, Any]:
    """A re-optimised fixed-time plan from observed flows: Co = (1.5 L + 5) / (1 - Y), greens split by y
    (SP 41 p. 78). y = q / s per approach; the critical y of a group is its largest. L = n x l + R with
    l from the register and R the all-red time per cycle (measured, passed in). Returns a derived suggestion."""
    register = register or Register.load()
    l = float(register.get("sp41.lost_time_per_phase_s").value)
    rows = read_csv(capacity_csv)
    y_by_group: dict[str, float] = defaultdict(float)
    for approach, group in approach_groups.items():
        rs = [r for r in rows if r["approach"] == approach]
        if not rs:
            raise ValueError(f"no capacity rows for approach {approach}")
        q = max(float(r["volume_pcu_h"]) for r in rs)
        s = _saturation(rs[0])
        y_by_group[group] = max(y_by_group[group], q / s)
    groups = sorted(y_by_group)
    lost = len(groups) * l + float(all_red_s)
    co = fixed_time_cycle(lost, [y_by_group[g] for g in groups])
    greens = green_split(co.value - lost, [y_by_group[g] for g in groups])
    return {"cycle_s": round(co.value, 1), "lost_time_s": lost, "y": {g: round(y_by_group[g], 4) for g in groups},
            "effective_green_s": {g: round(gr.value, 1) for g, gr in zip(groups, greens)},
            "sources": list(co.sources), "value_type": ValueType.DERIVED.value,
            "note": "effective greens; convert to displayed green and amber before using as a plan"}


# --- J: pre-SUMO scoring --------------------------------------------------------

SCORE_FIELDS = ["alternative", "criterion", "raw_value", "unit", "method", "note", "value_type"]
GREEN_DEFS = ("displayed_green", "green_plus_amber_minus_lost")


def _plan_green(plan: dict[str, Any], group: str, definition: str, lost_s: float) -> float:
    g = plan["groups"][group]
    green = float(g["green_s"])
    return green + float(g["amber_s"]) - lost_s if definition == "green_plus_amber_minus_lost" else green


def sp41_stage_timing(stages: list[dict[str, Any]], y: dict[str, float], definition: str, lost_s: float,
                      keep_within: bool = False) -> dict[str, Any]:
    """Greens for the given stages from the flow ratios y = q / s: Co = (1.5 L + 5) / (1 - Y), greens in the ratio
    of the stages' y (SP 41 p. 78). A group that is green in several stages needs its y only once over them. Each
    stage gives groups, amber_s and all_red_s; min_green_s is a floor. With keep_within (actuated) max_green_s is a
    ceiling, and when Y reaches 1 every stage runs to it.

    SP 41 has no rule for a shortest green. When one applies, the cycle gets longer, so the other greens are made longer
    with it: each keeps the V/C that SP 41's own cycle gives, Y Co / (Co - L). Otherwise the floor of a quiet road
    would push the busy roads over capacity. This step is ours, not SP 41's."""
    n = len(stages)
    # A stage first serves the groups that are green only there; a group with several stages gets the rest of its y in
    # the one it shares least (North's own lead), whatever order the stages are written in.
    where = {g: [i for i in range(n) if g in stages[i]["groups"]] for g in y}
    f = [max([y[g] for g in y if where[g] == [i]] + [0.0]) for i in range(n)]
    for g, at in where.items():
        if len(at) > 1:
            f[min(at, key=lambda i: len(stages[i]["groups"]))] += max(0.0, y[g] - sum(f[i] for i in at))
    amber = [float(s["amber_s"]) for s in stages]
    red = [float(s["all_red_s"]) for s in stages]
    # What a change costs: under "displayed green" the whole amber, else SP 41's lost time per phase.
    loss = [(a if definition == "displayed_green" else (lost_s if a > 0 else 0.0)) + r for a, r in zip(amber, red)]
    total_y, total_l = sum(f), sum(loss)
    if total_y >= 1:
        if not keep_within:
            raise ValueError(f"Y = {total_y:.3f} is 1 or more: no fixed plan with these stages can carry this flow")
        green = [float(s["max_green_s"]) for s in stages]
    else:
        eff = fixed_time_cycle(total_l, [total_y]).value - total_l
        x = total_y * (eff + total_l) / eff if eff else 1.0
        extra = [l - a - r for l, a, r in zip(loss, amber, red)]  # shown green = effective green + extra
        low = [float(s.get("min_green_s") or 0) - e for s, e in zip(stages, extra)]
        high = [float(s["max_green_s"]) - e if keep_within else math.inf for s, e in zip(stages, extra)]
        held: dict[int, float] = {}
        while True:
            rest = [i for i in range(n) if i not in held]
            spare = 1 - sum(f[i] for i in rest) / x
            cycle = (total_l + sum(held.values())) / spare if spare > 0 else math.inf
            need = {i: f[i] * cycle / x if f[i] else 0.0 for i in rest}
            # One stage at a time, the furthest below its floor first: holding it lengthens the cycle, which may lift the others.
            short = [i for i in rest if need[i] < low[i] - 1e-9]
            if short:
                i = min(short, key=lambda i: need[i] / low[i])
                held[i] = low[i]
                continue
            over = [i for i in rest if need[i] > high[i] + 1e-9]
            if not over:
                break
            i = max(over, key=lambda i: need[i] / high[i])
            held[i] = high[i]
        green = [held.get(i, need.get(i, 0.0)) + extra[i] if (f[i] or i in held) else 0.0 for i in range(n)]
    return {"stages": [{**s, "green_s": round(g, 1)} for s, g in zip(stages, green)], "Y": round(total_y, 4),
            "lost_time_s": round(total_l, 2)}


def hcm2000_delay(q: float, s: float, green: float, cycle: float, period_h: float, k: float, i: float) -> float:
    """Control delay per vehicle, d1 + d2, with no progression effect and no queue left from before (PF = 1, d3 = 0).
    Flow and saturation flow are in PCU/h, so this is delay per PCU."""
    cap = s * green / cycle
    x = q / cap
    d1 = cycle / 2 * (1 - green / cycle) ** 2 / (1 - min(1.0, x) * green / cycle)
    d2 = 900 * period_h * ((x - 1) + ((x - 1) ** 2 + 8 * k * i * x / (cap * period_h)) ** 0.5)
    return d1 + d2


def _flows(rows: list[dict[str, str]], approaches: list[str], stat: str) -> tuple[list[dict[str, float]], dict[str, float]]:
    """Flow per approach (PCU/h) for each case to score, and the saturation flows."""
    q: dict[str, dict[float, float]] = defaultdict(dict)
    sat = {}
    for a in approaches:
        rs = [r for r in rows if r["approach"] == a]
        if not rs:
            raise ValueError(f"no capacity rows for approach {a}")
        sat[a] = _saturation(rs[0])
        for r in rs:
            q[a][num(r.get("interval_start_s")) or 0.0] = float(r["volume_pcu_h"])
    if stat != "per_interval":
        pick = mean if stat == "mean" else max
        return [{a: pick(q[a].values()) for a in approaches}], sat
    starts = sorted({t for v in q.values() for t in v})
    return [{a: q[a].get(t, 0.0) for a in approaches} for t in starts], sat


def pre_sumo_scores(alternatives_json: Path, capacity_csv: Path, slot: str, params: dict[str, Any], out_dir: Path,
                    register: Register | None = None) -> Path:
    require(params, "approach_groups", "effective_green", "congestion_measure", "volume_stat", "delay_method",
            why="how scores are formed is open (O13): approach groups, effective green, congestion measure, "
                "volume statistic and the delay method")
    if params["congestion_measure"] not in ("max_vc", "flow_weighted_vc", "mean_delay"):
        raise ValueError("congestion_measure must be max_vc, flow_weighted_vc or mean_delay")
    if params["volume_stat"] not in ("mean", "max", "per_interval"):
        raise ValueError("volume_stat must be mean, max or per_interval")
    if params["effective_green"] not in GREEN_DEFS:
        raise ValueError(f"effective_green must be one of {GREEN_DEFS}")
    if params["delay_method"] not in ("none", "hcm2000"):
        raise ValueError("delay_method must be none or hcm2000")
    register = register or Register.load()
    lost = float(register.get("sp41.lost_time_per_phase_s").value)
    k = i_factor = None
    delay_gap, delay_source = "no delay formula in the register (T28)", ""
    if params["delay_method"] == "hcm2000":
        require(params, "analysis_period_h", why="length of the period the flows were counted over, in hours")
        try:
            entry = register.get("hcm2000.delay_factors")
            k, i_factor = float(entry.value["k_pretimed"]), float(entry.value["i_isolated"])
            delay_gap, delay_source = None, entry.citation
        except SourceGap as e:
            delay_gap = str(e)
    if params["congestion_measure"] == "mean_delay" and delay_gap:
        raise SourceGap(f"congestion_measure mean_delay needs a delay method: {delay_gap}")
    data = json.loads(Path(alternatives_json).read_text(encoding="utf-8"))
    groups = params["approach_groups"]
    cases, sat = _flows(read_csv(capacity_csv), list(groups), params["volume_stat"])
    co2: dict[str, float] = defaultdict(float)
    emissions_csv = Path(capacity_csv).with_name("emissions.csv")
    if emissions_csv.is_file():
        for r in read_csv(emissions_csv):
            if r.get("pollutant") == "CO2" and num(r.get("value")) is not None:
                co2[r["approach"]] += float(r["value"])
    out, base_delay = [], {}
    for alt in [data["existing"], *data["alternatives"]]:
        aid, control = alt["id"], alt["control"]
        add = lambda crit, val, unit, method, note: out.append({
            "alternative": aid, "criterion": crit, "raw_value": round(val, 4) if val is not None else "", "unit": unit,
            "method": method, "note": note,
            "value_type": "" if val is None else (ValueType.ESTIMATED if crit in ("delay", "emission") else ValueType.DERIVED).value})
        if control == "adaptive" or (control == "actuated" and not alt.get("stages")):
            why = f"not scorable: {control} control " + ("needs stages with min_green_s and max_green_s"
                                                         if control == "actuated" else "has no formula in the register")
            for crit in ("congestion", "delay", "emission"):
                add(crit, None, "", "", why + " (limit recorded, ARCHITECTURE 8)")
            continue
        vc: dict[str, list[tuple[float, float]]] = defaultdict(list)
        dl: dict[str, list[tuple[float, float]]] = defaultdict(list)
        used = []
        for flows in cases:
            plan = alt.get("plan")
            if control == "actuated":
                y: dict[str, float] = defaultdict(float)
                for a, g in groups.items():
                    y[g] = max(y[g], flows[a] / sat[a])
                plan = timeline(sp41_stage_timing(alt["stages"], y, params["effective_green"], lost, True)["stages"])
            used.append(plan["cycle_s"])
            for a, g in groups.items():
                if g not in plan["groups"]:
                    raise ValueError(f"{aid}: plan has no phase group {g!r} (approach {a})")
                green, q = _plan_green(plan, g, params["effective_green"], lost), flows[a]
                vc[a].append((q / (green * sat[a] / float(plan["cycle_s"])), q))
                if delay_gap is None:
                    dl[a].append((hcm2000_delay(q, sat[a], green, float(plan["cycle_s"]),
                                                float(params["analysis_period_h"]), k, i_factor), q))
        wmean = lambda xs: sum(v * w for v, w in xs) / sum(w for _, w in xs) if sum(w for _, w in xs) else 0.0
        how = ("actuated, approximated as a fixed plan re-timed for each interval (SP 41 p. 78); " if control == "actuated" else "") \
            + f"cycle {min(used):.0f} to {max(used):.0f} s"
        for a in groups:
            worst = max(v for v, _ in vc[a])
            add(f"vc_{a}", worst if params["volume_stat"] != "mean" else wmean(vc[a]), "ratio",
                "V/C with capacity = g x s / c (SP 41 p. 75)",
                how + ("; V/C is 1 or more: oversaturated" if worst >= 1 else ""))
        delays = {a: wmean(dl[a]) for a in groups} if delay_gap is None else {}
        for a, d in delays.items():
            add(f"delay_{a}", d, "s/PCU", f"HCM 2000 control delay ({delay_source})", how)
        mean_delay = wmean([x for a in groups for x in dl[a]]) if delays else None
        every = [x for a in groups for x in vc[a]]
        if params["congestion_measure"] == "mean_delay":
            add("congestion", mean_delay, "s/PCU", "flow-weighted mean delay", "lower is less congested")
        else:
            add("congestion", max(v for v, _ in every) if params["congestion_measure"] == "max_vc" else wmean(every),
                "ratio", params["congestion_measure"], "lower is less congested")
        add("delay", mean_delay, "s/PCU", params["delay_method"], how if mean_delay is not None else f"gap: {delay_gap}")
        if aid == "existing":
            base_delay = delays
        if not delays:
            add("emission", None, "", "needs delay or idle time under the plan", "gap until the delay method exists")
        elif not all(co2.get(a) for a in groups):
            add("emission", None, "", "observed idle CO2 x change in delay",
                f"gap: no idle CO2 for {[a for a in groups if not co2.get(a)]} in emissions.csv")
        else:
            add("emission", sum(co2[a] * delays[a] / base_delay[a] for a in groups), "g CO2",
                "observed idle CO2 x (delay under the plan / delay under the existing plan)",
                "assumes idling changes in proportion to delay; idle CO2 factors: source not checked")
    path = write_csv(Path(out_dir) / "pre_sumo_scores.csv", SCORE_FIELDS, out)
    write_meta(Path(out_dir) / "pre_sumo_scores.run.json", "J.pre_sumo_scoring", slot,
               {"alternatives": alternatives_json, "capacity_vc": capacity_csv,
                **({"emissions": emissions_csv} if emissions_csv.is_file() else {})},
               {**params, "flows_pcu_h": cases, "saturation_pcu_h": sat})
    return path


# --- K: MCE -----------------------------------------------------------------------

MCE_FIELDS = ["alternative", "criterion", "raw_value", "normalised_score", "weight", "weighted", "evidence"]
SENS_FIELDS = ["criterion", "change", "weights", "winner", "ranking", "winner_changed"]


def _rank(alts: list[str], norm: dict[str, dict[str, float]], weights: dict[str, float]) -> list[tuple[str, float]]:
    totals = {a: sum(weights[c] * norm[c][a] for c in weights) for a in alts}
    return sorted(totals.items(), key=lambda kv: -kv[1])


def mce(alternatives_json: Path, scores_csv: Path, slot: str, params: dict[str, Any], out_dir: Path) -> Path:
    require(params, "weights", "directions", "manual_scores", "scale", "equal_criterion", "sensitivity_step",
            why="MCE weights, directions, scale, how an equal criterion is scored and the sensitivity step (O13)")
    weights = {c: float(w) for c, w in params["weights"].items()}
    if set(weights) != set(CRITERIA):
        raise ValueError(f"weights must cover exactly {CRITERIA}")
    if abs(sum(weights.values()) - 1) > 1e-6:
        raise ValueError(f"weights add up to {sum(weights.values())}, not 1")
    if params["equal_criterion"] not in ("score_zero", "score_one", "drop_and_reweight"):
        raise ValueError("equal_criterion must be score_zero, score_one or drop_and_reweight")
    data = json.loads(Path(alternatives_json).read_text(encoding="utf-8"))
    alts = [a["id"] for a in data["alternatives"]]
    scores = read_csv(scores_csv)
    existing = {r["criterion"]: num(r["raw_value"]) for r in scores if r["alternative"] == "existing"}
    raw: dict[str, dict[str, float]] = {c: {} for c in CRITERIA}
    evidence: dict[tuple[str, str], str] = {}
    missing: dict[tuple[str, str], str] = {}
    for a in alts:
        mine = {r["criterion"]: r for r in scores if r["alternative"] == a}
        for c in ("congestion", "emission"):
            v, base = num((mine.get(c) or {}).get("raw_value")), existing.get(c)
            if v is None or base is None:
                missing[(a, c)] = (mine.get(c) or {}).get("note", "no score")
                continue
            raw[c][a] = base - v  # reduction against the existing plan
            evidence[(a, c)] = f"existing {base} - {a} {v} (pre_sumo_scores.csv)"
        for c in ("safety", "cost", "land"):
            v = (params["manual_scores"].get(c) or {}).get(a)
            if v is None:
                missing[(a, c)] = "no score given in manual_scores"
                continue
            raw[c][a] = float(v)
            evidence[(a, c)] = f"manual score on the scale {params['scale']}"
    policy = params.get("missing_criteria", "error")
    if policy not in ("error", "drop_and_reweight"):
        raise ValueError("missing_criteria must be error or drop_and_reweight")
    dropped = sorted({c for (_, c) in missing}) if policy == "drop_and_reweight" else []
    excluded = {} if dropped else {a: f"{c}: {why}" for (a, c), why in missing.items()}
    if policy == "error" and missing:
        raise ValueError("criteria without scores (set missing_criteria: drop_and_reweight to drop them, a "
                         "method decision under O13): " + "; ".join(f"{a}/{c}: {why}" for (a, c), why in missing.items()))
    criteria = [c for c in CRITERIA if c not in dropped]
    if not criteria:
        raise ValueError("no criterion has scores for every alternative")
    ranked = list(alts)
    directions = params["directions"]
    norm: dict[str, dict[str, float]] = {}
    w = {c: weights[c] for c in criteria}
    for c in criteria:
        if directions.get(c) not in ("higher_is_better", "lower_is_better"):
            raise ValueError(f"direction for {c} must be higher_is_better or lower_is_better")
        vals = [raw[c][a] for a in ranked]
        lo, hi = min(vals), max(vals)
        if hi == lo:
            if params["equal_criterion"] == "drop_and_reweight":
                w.pop(c)
                continue
            norm[c] = {a: 0.0 if params["equal_criterion"] == "score_zero" else 1.0 for a in ranked}
        else:
            x = {a: (raw[c][a] - lo) / (hi - lo) for a in ranked}
            norm[c] = x if directions[c] == "higher_is_better" else {a: 1 - v for a, v in x.items()}
    if not w:
        raise ValueError("every remaining criterion is equal for all alternatives; nothing to rank on")
    total_w = sum(w.values())
    w = {c: v / total_w for c, v in w.items()}
    ranking = _rank(ranked, norm, w)
    rows = [{"alternative": a, "criterion": c, "raw_value": round(raw[c][a], 4),
             "normalised_score": round(norm[c][a], 4) if c in norm else "", "weight": round(w.get(c, 0), 4),
             "weighted": round(w.get(c, 0) * norm[c][a], 4) if c in norm else "", "evidence": evidence.get((a, c), "")}
            for a in ranked for c in criteria]
    write_csv(Path(out_dir) / "mce_scores.csv", MCE_FIELDS, rows)
    step, sens = float(params["sensitivity_step"]), []
    for c in w:
        for sign in (-1, 1):
            nw = dict(w)
            nw[c] = max(0.0, nw[c] + sign * step)
            rest = sum(v for k, v in w.items() if k != c)
            for k in nw:
                if k != c:
                    nw[k] = w[k] / rest * (1 - nw[c]) if rest else 0.0
            r = _rank(ranked, norm, nw)
            sens.append({"criterion": c, "change": f"{sign * step:+}", "weights": json.dumps({k: round(v, 3) for k, v in nw.items()}),
                         "winner": r[0][0], "ranking": " > ".join(a for a, _ in r), "winner_changed": r[0][0] != ranking[0][0]})
    write_csv(Path(out_dir) / "mce_sensitivity.csv", SENS_FIELDS, sens)
    selected = {"slot": slot, "selected": ranking[0][0], "total": round(ranking[0][1], 4),
                "ranking": [{"alternative": a, "total": round(t, 4)} for a, t in ranking], "excluded": excluded,
                "criteria_dropped": {c: sorted({why for (_, cc), why in missing.items() if cc == c}) for c in dropped},
                "weights_used": w, "stable_under_sensitivity": not any(s["winner_changed"] for s in sens),
                "plan": next(a for a in data["alternatives"] if a["id"] == ranking[0][0]),
                "note": "Selected before SUMO from analytical scores (D8); SUMO results do not change this."}
    out = Path(out_dir) / "selected_alternative.json"
    out.write_text(json.dumps(selected, indent=2) + "\n", encoding="utf-8")
    write_meta(Path(out_dir) / "mce.run.json", "K.mce", slot, {"alternatives": alternatives_json, "scores": scores_csv},
               params)
    return out
