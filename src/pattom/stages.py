"""Signal plans whose greens overlap (T19, T27, T31).

Pattom does not run simple two-phase control: North turns green first, South joins it, both stop
together, then East and then West run alone. A plan is therefore a timeline per phase group:

    {"cycle_s": 135, "groups": {"N": {"start_s": 0, "green_s": 58, "amber_s": 4}, "S": {"start_s": 19, ...}}}

An alternative may be written as stages instead, in the order they run:

    stages:
      - {groups: [N], green_s: 15, amber_s: 0, all_red_s: 0}
      - {groups: [N, S], green_s: 39, amber_s: 4, all_red_s: 1}

A group that is also in the next stage stays green through the change; the amber is shown only to groups
that stop. An actuated stage has min_green_s and max_green_s instead of green_s. Plans without start_s keep
the older one-group-after-another behaviour.
"""

from __future__ import annotations

import math
from statistics import mean
from typing import Any


def _durations(stage: dict[str, Any], i: int) -> tuple[float, float, float]:
    for k in ("groups", "green_s", "amber_s", "all_red_s"):
        if stage.get(k) is None or stage.get(k) == []:
            raise ValueError(f"stage {i + 1}: missing {k}")
    g, a, r = (float(stage[k]) for k in ("green_s", "amber_s", "all_red_s"))
    if g <= 0 or a < 0 or r < 0:
        raise ValueError(f"stage {i + 1}: green_s must be positive, amber_s and all_red_s zero or more")
    return g, a, r


def timeline(stages: list[dict[str, Any]]) -> dict[str, Any]:
    """The cycle and each group's start, green and amber, from fixed-time stages."""
    n = len(stages)
    if n < 2:
        raise ValueError("a plan needs at least two stages")
    dur = [_durations(s, i) for i, s in enumerate(stages)]
    begin = [sum(sum(d) for d in dur[:i]) for i in range(n)]
    out: dict[str, dict[str, float]] = {}
    for g in dict.fromkeys(g for s in stages for g in s["groups"]):
        on = [g in s["groups"] for s in stages]
        if all(on):
            raise ValueError(f"group {g} is green in every stage; it never stops")
        starts = [i for i in range(n) if on[i] and not on[i - 1]]
        if len(starts) > 1:
            raise ValueError(f"group {g} has two separate greens in one cycle; not supported")
        i, green = starts[0], 0.0
        while on[(i + 1) % n]:
            green += sum(dur[i])
            i = (i + 1) % n
        out[g] = {"start_s": round(begin[starts[0]], 2), "green_s": round(green + dur[i][0], 2), "amber_s": dur[i][1]}
    return {"cycle_s": round(sum(sum(d) for d in dur), 2), "groups": out}


def circular_mean(values: list[float], period: float) -> float:
    """Mean of times that wrap round at the cycle length."""
    x = [2 * math.pi * v / period for v in values]
    return (math.atan2(mean(map(math.sin, x)), mean(map(math.cos, x))) / (2 * math.pi) * period) % period


def group_starts(starts: dict[str, list[float]], cycle_s: float, reference: str) -> dict[str, float]:
    """Mean start of green of every group after the reference group's start of green.

    Each start is measured from the latest reference start before it, so a small error in the mean cycle does
    not build up over a long recording."""
    ref = sorted(starts[reference])
    out = {}
    for g, ts in starts.items():
        off = []
        for t in ts:
            before = [r for r in ref if r <= t]
            off.append((t - (before[-1] if before else ref[0])) % cycle_s)
        out[g] = 0.0 if g == reference else round(circular_mean(off, cycle_s), 2)
    return out


def _state(plan: dict[str, Any], group: str, t: float) -> str:
    g, c = plan["groups"][group], float(plan["cycle_s"])
    x = (t - float(g["start_s"])) % c
    return "G" if x < float(g["green_s"]) else "y" if x < float(g["green_s"]) + float(g["amber_s"]) else "r"


def has_timeline(plan: dict[str, Any]) -> bool:
    return bool(plan.get("groups")) and all("start_s" in g for g in plan["groups"].values())


def phases(plan: dict[str, Any], compatible: list[list[str]]) -> list[dict[str, Any]]:
    """Controller phases of a fixed timeline: [{duration_s, states: {group: G, y or r}}], in whole seconds
    (the SUMO step). Groups shown green or amber together must be listed as compatible."""
    c = round(float(plan["cycle_s"]))
    whole = {"cycle_s": c, "groups": {}}
    for g, v in plan["groups"].items():
        a = round(float(v["start_s"]))
        b = round(float(v["start_s"]) + float(v["green_s"]))
        d = round(float(v["start_s"]) + float(v["green_s"]) + float(v["amber_s"]))
        if not 0 < d - a < c:
            raise ValueError(f"group {g}: green and amber ({d - a} s) must fit inside the cycle ({c} s)")
        whole["groups"][g] = {"start_s": a % c, "green_s": b - a, "amber_s": d - b}
    pairs = {frozenset(p) for grp in compatible for p in ((x, y) for x in grp for y in grp if x != y)}
    out: list[dict[str, Any]] = []
    for t in range(c):
        states = {g: _state(whole, g, t) for g in whole["groups"]}
        on = [g for g, s in states.items() if s != "r"]
        for i, x in enumerate(on):
            for y in on[i + 1:]:
                if frozenset((x, y)) not in pairs:
                    raise ValueError(f"groups {x} and {y} are both green or amber at {t} s of the cycle, and they are "
                                     "not listed in compatible_groups")
        if out and out[-1]["states"] == states:
            out[-1]["duration_s"] += 1
        else:
            out.append({"duration_s": 1, "states": states})
    return out


def actuated_phases(stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Controller phases of actuated stages, with the shortest and longest green of each."""
    groups = list(dict.fromkeys(g for s in stages for g in s["groups"]))
    out = []
    for i, s in enumerate(stages):
        for k in ("groups", "min_green_s", "max_green_s", "amber_s", "all_red_s"):
            if s.get(k) is None or s.get(k) == []:
                raise ValueError(f"actuated stage {i + 1}: missing {k}")
        if not 0 < float(s["min_green_s"]) <= float(s["max_green_s"]):
            raise ValueError(f"actuated stage {i + 1}: needs 0 < min_green_s <= max_green_s")
        nxt = stages[(i + 1) % len(stages)]["groups"]
        out.append({"duration_s": float(s["min_green_s"]), "min_s": float(s["min_green_s"]), "max_s": float(s["max_green_s"]),
                    "states": {g: "G" if g in s["groups"] else "r" for g in groups}})
        for key, ch in (("amber_s", "y"), ("all_red_s", "r")):
            if float(s[key]) > 0:
                out.append({"duration_s": float(s[key]),
                            "states": {g: ("G" if g in nxt else ch) if g in s["groups"] else "r" for g in groups}})
    return out
