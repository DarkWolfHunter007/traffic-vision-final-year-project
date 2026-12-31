"""The existing case alone, with a free-left lane. All numbers are software test fixtures, not site data."""

import json
import shutil
import xml.etree.ElementTree as ET

import pytest
import yaml

from pattom.sumo import build_inputs, demand
from pattom.tables import write_csv

pytestmark = pytest.mark.skipif(not shutil.which("netconvert"), reason="SUMO is not installed")
FIELDS = ["interval_start_s", "interval_end_s", "line_name", "line_type", "approach", "movement", "class", "count"]
PLAN = {"cycle_s": 100, "groups": {"N": {"start_s": 0, "green_s": 40, "amber_s": 4}, "S": {"start_s": 10, "green_s": 30, "amber_s": 4},
                                   "E": {"start_s": 44, "green_s": 20, "amber_s": 4}, "W": {"start_s": 68, "green_s": 28, "amber_s": 4}}}
PARAMS = {"approach_groups": {"north": "N", "south": "S", "east": "E", "west": "W"}, "compatible_groups": [["N", "S"]],
          "free_left": ["south"], "lateral_resolution_m": 0.3, "step_length_s": 0.25, "phase_order": ["N", "S", "E", "W"],
          "all_red_s": 0, "demand_line_type": "entry", "unknown_movement": "exclude", "min_interval_s": 300}


@pytest.fixture
def site(tmp_path):
    counts = write_csv(tmp_path / "interval_counts.csv", FIELDS, [
        dict(zip(FIELDS, (a, b, ln, "entry", ap, mv, "car", 10)))
        for a, b in ((0, 300), (300, 320))
        for ln, ap, mv in (("S_in", "south", "through"), ("S_left_in", "south", "free_left"), ("N_in", "north", "through"))])
    lines = tmp_path / "lines.yaml"
    lines.write_text(yaml.safe_dump({
        "lines": [{"name": n, "approach": a} for n, a in (("S_in", "south"), ("S_left_in", "south"), ("N_in", "north"),
                                                          ("N_leave", "north"), ("S_leave", "south"), ("W_leave", "west"))],
        "movements": [{"approach": "south", "movement": "through", "entry_line": "S_in", "exit_line": "N_leave"},
                      {"approach": "south", "movement": "free_left", "entry_line": "S_left_in", "exit_line": "W_leave"},
                      {"approach": "north", "movement": "through", "entry_line": "N_in", "exit_line": "S_leave"}]}))
    arm = lambda x, y: {"end_xy": [x, y], "lanes_in": 2, "lanes_out": 2, "speed_kmh": 40, "width_out_m": 7}
    spec = {"centre_xy": [0, 0], "approaches": {"north": arm(0, 200), "south": arm(0, -200), "east": arm(200, 0), "west": arm(-200, 0)},
            "vtypes": {"car": {"length_m": 4, "width_m": 1.7, "min_gap_m": 2, "max_speed_kmh": 40, "accel": 1, "decel": 1}}}
    spec["approaches"]["south"]["slip_left"] = {"to": "west", "width_m": 5.0}
    (tmp_path / "sumo.yaml").write_text(yaml.safe_dump(spec))
    (tmp_path / "alts.json").write_text(json.dumps({"existing": {"control": "fixed", "plan": PLAN}}))
    return tmp_path, counts, lines


def build(site, selected=None, **change):
    d, counts, lines = site
    return json.loads(build_inputs(counts, d / "alts.json", selected, lines, d / "sumo.yaml", "t", {**PARAMS, **change}, d / "out").read_text())


def test_existing_case_alone_with_a_free_left_lane(site):
    info = build(site)
    assert list(info["cases"]) == ["existing"] and info["selected"] is None and info["end_s"] == 300
    slip = [i for i, l in enumerate(info["links"]) if (l["from"], l["to"]) == ("south", "west_slip")]
    assert len(slip) == 1
    phases = [p.get("state") for p in ET.parse(site[0] / "out" / "tls_existing.add.xml").getroot().iter("phase")]
    assert all(p[slip[0]] == "g" for p in phases)  # never held by the signal
    net = ET.parse(site[0] / "out" / "pattom.net.xml").getroot()
    lanes = {l.get("id"): l for e in net.iter("edge") for l in e.iter("lane")}
    assert float(lanes["in_south_0"].get("width")) == 5.0 and "in_south_2" in lanes and "in_north_2" not in lanes
    from_slip = {c.get("to") for c in net.iter("connection") if c.get("from") == "in_south" and c.get("fromLane") == "0"}
    from_main = {c.get("to") for c in net.iter("connection") if c.get("from") == "in_south" and c.get("fromLane") != "0"}
    assert from_slip == {"out_west_slip"} and from_main == {"out_north", "out_east"}


def test_a_free_left_lane_must_be_free(site):
    with pytest.raises(ValueError, match="free_left"):
        build(site, free_left=[])


def test_short_interval_is_left_out_of_the_demand(site):
    exits = {("south", "through"): "north", ("north", "through"): "south"}
    assert {f["end"] for f in demand(site[1], exits, "entry", "exclude")[0]} == {300.0, 320.0}
    assert {f["end"] for f in demand(site[1], exits, "entry", "exclude", 300)[0]} == {300.0}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
def test_film_of_one_case_and_of_two(site):
    from pattom.sumo_view import film

    inputs = site[0] / "out" / "sumo_inputs.json"
    build(site)
    one = film(inputs, site[0] / "one.mp4", 1, 40, 52, 3, size=(640, 360))
    with pytest.raises(ValueError, match="MCE"):  # no simulated numbers before a plan is selected
        film(inputs, site[0] / "no.mp4", 1, 40, 52, 3, counters=True)
    sel = site[0] / "selected.json"
    sel.write_text(json.dumps({"plan": {"id": "T1", "control": "fixed", "plan": {**PLAN, "cycle_s": 110}}}))
    assert list(build(site, sel)["cases"]) == ["existing", "selected"]
    two = film(inputs, site[0] / "two.mp4", 1, 40, 52, 3, counters=True, size=(640, 360))
    assert one.stat().st_size > 1000 and two.stat().st_size > 1000
