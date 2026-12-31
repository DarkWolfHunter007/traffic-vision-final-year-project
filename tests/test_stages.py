"""Overlapping signal plans. Numbers are software fixtures, not site values."""

import pytest

from pattom.stages import actuated_phases, circular_mean, group_starts, phases, timeline
from pattom.sumo import link_states

STAGES = [{"groups": ["N"], "green_s": 20, "amber_s": 0, "all_red_s": 0},
          {"groups": ["N", "S"], "green_s": 40, "amber_s": 4, "all_red_s": 1},
          {"groups": ["E"], "green_s": 30, "amber_s": 4, "all_red_s": 1},
          {"groups": ["W"], "green_s": 20, "amber_s": 4, "all_red_s": 1}]


def test_timeline_carries_a_group_through_two_stages():
    t = timeline(STAGES)
    assert t["cycle_s"] == 125
    assert t["groups"]["N"] == {"start_s": 0, "green_s": 60, "amber_s": 4}
    assert t["groups"]["S"] == {"start_s": 20, "green_s": 40, "amber_s": 4}
    assert t["groups"]["E"]["start_s"] == 65


def test_timeline_wraps_round_the_cycle():
    t = timeline(STAGES[1:] + STAGES[:1])
    assert t["groups"]["N"]["green_s"] == 60 and t["groups"]["N"]["start_s"] == 105


def test_group_with_two_greens_is_refused():
    with pytest.raises(ValueError, match="two separate greens"):
        timeline([STAGES[0], STAGES[2], STAGES[0], STAGES[3]])


def test_phases_cover_the_cycle_and_need_compatible_groups():
    plan = timeline(STAGES)
    ph = phases(plan, [["N", "S"]])
    assert sum(p["duration_s"] for p in ph) == 125
    assert ph[0] == {"duration_s": 20, "states": {"N": "G", "S": "r", "E": "r", "W": "r"}}
    assert ph[1]["states"]["S"] == "G" and ph[2]["states"] == {"N": "y", "S": "y", "E": "r", "W": "r"}
    with pytest.raises(ValueError, match="not listed in compatible_groups"):
        phases(plan, [])


def test_actuated_phases_keep_a_continuing_group_green():
    st = [{**s, "min_green_s": 10, "max_green_s": 50} for s in STAGES]
    st[0]["amber_s"] = 3
    ph = actuated_phases(st)
    assert ph[0]["min_s"] == 10 and ph[0]["max_s"] == 50
    assert ph[1]["states"]["N"] == "G"  # N goes on into the next stage


def test_starts_wrap_and_do_not_drift():
    assert circular_mean([99, 1], 100) == pytest.approx(0, abs=1e-6)
    ref = [0, 100.5, 201, 301.5]
    assert group_starts({"S": ref, "E": [t + 50 for t in ref]}, 100, "S") == {"S": 0.0, "E": 50.0}


def test_right_turn_gives_way_only_when_opposite_is_green():
    links = [{"from": "north", "to": "south", "dir": "s"}, {"from": "north", "to": "west", "dir": "r"},
             {"from": "north", "to": "east", "dir": "l"}, {"from": "south", "to": "north", "dir": "s"}]
    groups = {"north": "N", "south": "S"}
    assert link_states(links, {"N": "G", "S": "r"}, groups, []) == "GGGr"
    assert link_states(links, {"N": "G", "S": "G"}, groups, []) == "GgGG"
    assert link_states(links, {"N": "r", "S": "r"}, groups, ["north"]) == "rrgr"


def test_sp41_stage_timing_counts_an_overlapping_group_once():
    from pattom.alternatives import sp41_stage_timing

    st = [{"groups": ["N"], "amber_s": 0, "all_red_s": 0, "min_green_s": 7}, *[{**s, "min_green_s": 7} for s in STAGES[1:]]]
    r = sp41_stage_timing(st, {"N": 0.3, "S": 0.2, "E": 0.2, "W": 0.1}, "green_plus_amber_minus_lost", 2.0)
    assert r["Y"] == pytest.approx(0.6) and r["lost_time_s"] == 9  # three changes: 3 x 2 s lost + 3 x 1 s all red
    greens = [s["green_s"] for s in r["stages"]]
    # Co = (1.5 x 9 + 5) / 0.4 = 46.25 s, so V/C = 0.6 x 46.25 / 37.25 = 0.745. W would get 4.2 s and is held at 7 (9 s
    # effective), so the cycle is (9 + 9) / (1 - 0.5 / 0.745) = 54.7 s and N leads by 0.1 x 54.7 / 0.745 = 7.3 s;
    # N+S and E get 14.7 s effective, shown as 2 s less.
    assert greens == [pytest.approx(7.3, abs=0.1), pytest.approx(12.7, abs=0.1), pytest.approx(12.7, abs=0.1), 7]
    turned = sp41_stage_timing(st[1:] + st[:1], {"N": 0.3, "S": 0.2, "E": 0.2, "W": 0.1}, "green_plus_amber_minus_lost", 2.0)
    assert [s["green_s"] for s in turned["stages"]] == greens[1:] + greens[:1]  # the order they are written in does not matter
    with pytest.raises(ValueError, match="1 or more"):
        sp41_stage_timing(st, {"N": 0.5, "S": 0.2, "E": 0.3, "W": 0.3}, "displayed_green", 2.0)


def test_hcm_delay_against_a_hand_calculation():
    from pattom.alternatives import hcm2000_delay

    # c = 1800 x 40 / 100 = 720, X = 0.5: d1 = 50 x 0.36 / 0.8 = 22.5
    # d2 = 900 x 0.25 x (-0.5 + sqrt(0.25 + 8 x 0.5 x 0.5 / (720 x 0.25))) = 2.47
    assert hcm2000_delay(360, 1800, 40, 100, 0.25, 0.5, 1.0) == pytest.approx(24.97, abs=0.02)


def test_unknown_movements_fall_back_to_the_approach_shares(tmp_path):
    from pattom.sumo import demand

    f = tmp_path / "c.csv"
    f.write_text("interval_start_s,interval_end_s,line_type,approach,class,movement,count\n"
                 "0,900,entry,north,car,through,30\n0,900,entry,north,car,right,10\n"
                 "0,900,entry,north,bus,unknown,4\n0,900,entry,north,car,unknown,8\n", encoding="utf-8")
    flows, rep = demand(f, {("north", "through"): "south", ("north", "right"): "west"}, "entry", "proportional")
    got = {(x["class"], x["to"]): x["veh_per_h"] / 4 for x in flows}
    assert got == {("car", "south"): 36, ("car", "west"): 12, ("bus", "south"): 3, ("bus", "west"): 1}
    assert rep["spread_vehicles"] == 12


def test_a_free_left_lane_keeps_its_own_unknown_vehicles(tmp_path):
    from pattom.sumo import demand

    f = tmp_path / "c.csv"
    f.write_text("interval_start_s,interval_end_s,line_name,line_type,approach,class,movement,count\n"
                 "0,3600,S_in,entry,south,car,through,50\n0,3600,S_left_in,entry,south,car,free_left,20\n"
                 "0,3600,S_left_in,entry,south,car,unknown,10\n", encoding="utf-8")
    flows, _ = demand(f, {("south", "through"): "north", ("south", "free_left"): "west"}, "entry", "proportional")
    assert {x["to"]: x["veh_per_h"] for x in flows} == {"north": 50, "west": 30}


def test_vehicle_types_come_from_the_register():
    from pattom.sumo import registered_vtypes

    v = registered_vtypes({"truck": {"register_row": "bus", "max_speed_kmh": 40, "length_m": 8.0}})["truck"]
    assert v["length_m"] == 8.0 and v["width_m"] == 2.1 and v["extra"]["carFollowModel"] == "IDM" and v["extra"]["tau"] == 1.0


def test_count_check_ignores_lines_not_counted_by_hand(tmp_path):
    from pattom.count_check import compare

    m, a = tmp_path / "m.csv", tmp_path / "interval_counts.csv"
    m.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N_in,car,10\n", encoding="utf-8")
    a.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N_in,car,9\n0,60,N_arrival,car,5\n", encoding="utf-8")
    rows = compare(m, a).read_text(encoding="utf-8")
    assert "N_arrival" not in rows and "ALL,ALL,10,9,-1,-10.0" in rows
    m.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N_in,car,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no count typed"):
        compare(m, a)


def test_a_shortest_green_does_not_overload_the_other_roads():
    """Test values. Without the correction the quiet stage's floor lengthens the cycle and stage A goes over capacity."""
    from pattom.alternatives import sp41_stage_timing

    stage = lambda g, lo, hi=60: {"groups": [g], "amber_s": 4, "all_red_s": 0, "min_green_s": lo, "max_green_s": hi}
    y = {"A": 0.45, "B": 0.15, "C": 0.05}
    vc = lambda t: {s["groups"][0]: y[s["groups"][0]] * sum(q["green_s"] + 4 for q in t["stages"]) / s["green_s"] for s in t["stages"]}
    plain = vc(sp41_stage_timing([stage(g, 0) for g in "ABC"], y, "displayed_green", 2.0))
    floored = sp41_stage_timing([stage(g, 15) for g in "ABC"], y, "displayed_green", 2.0)
    got = vc(floored)
    assert floored["stages"][2]["green_s"] == 15 and floored["stages"][1]["green_s"] >= 15
    assert got["A"] == pytest.approx(plain["A"], abs=0.01) and got["C"] < plain["C"]
    capped = sp41_stage_timing([stage(g, 15, 30) for g in "ABC"], y, "displayed_green", 2.0, keep_within=True)
    assert max(s["green_s"] for s in capped["stages"]) == 30
