"""Delay, queue, emissions, indicators and congestion index on a synthetic run."""

import csv
import json

import pytest
import yaml

from pattom import congestion, delay, emissions, indicators

APPROACH_ZONE = [[0, 0], [100, 0], [100, 400], [0, 400]]


def _write_csv(path, header, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


@pytest.fixture
def run(tmp_path):
    """Two cars on the north approach. Pixel v = 10 * ground y; ground y is metres from the stop line.
    Car 1 stops 20 s at 10 m; car 2 never stops. Signal N: green at 0, 60 s cycle."""
    rows = []
    def add(tid, t, y):
        v = 10 * y
        rows.append([int(t * 10), t, tid, "car", 0.9, 40, v - 20, 60, v, 0.0, y])
    t = 0.0
    y = 30.0
    while t <= 60:  # car 1: drives 30 -> 10 m by t=10, stopped until t=30, then on to 0
        if t <= 10:
            y = 30 - 2 * t
        elif t <= 30:
            y = 10.0
        else:
            y = 10 - 2 * (t - 30)  # crosses the stop line at t=35 and leaves the zone
        add(1, round(t, 1), y)
        t += 0.5
    for i in range(30):  # car 2: constant 5 m/s
        add(2, i * 0.5, 39 - 2.5 * i * 0.5)
    _write_csv(tmp_path / "tracks.csv",
               ["frame", "time_s", "track_id", "class", "confidence", "x1", "y1", "x2", "y2", "ground_x_m", "ground_y_m"],
               rows)
    _write_csv(tmp_path / "track_summary.csv", ["track_id", "majority_class"], [[1, "car"], [2, "car"]])
    meta = {"slot": "peak", "video_file": "v", "video_sha256": "x", "fps": 10, "width": 100, "height": 400,
            "tracker": "bytetrack"}
    (tmp_path / "tracks.run.json").write_text(json.dumps(meta))
    (tmp_path / "counting.run.json").write_text(json.dumps(meta))
    defs = {"definition_version": "test-1", "approved": True, "stopped_speed_kmh": 2.0, "speed_window_s": 2.0,
            "max_gap_s": 1.0, "approaches": {"north": {"zone_px": APPROACH_ZONE, "stop_point_m": [0.0, 0.0],
                                                       "signal_head": "N"}}}
    (tmp_path / "definitions.yaml").write_text(yaml.safe_dump(defs))
    (tmp_path / "signals.csv").write_text("time_s,signal_head,state\n0,N,red\n25,N,green\n55,N,amber\n58,N,red\n"
                                          "85,N,green\n115,N,amber\n")
    return tmp_path


def test_unapproved_definitions_refused(run):
    d = yaml.safe_load((run / "definitions.yaml").read_text())
    d["approved"] = False
    (run / "definitions.yaml").write_text(yaml.safe_dump(d))
    with pytest.raises(PermissionError):
        delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900)
    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900, allow_draft=True)
    rows = list(csv.DictReader(open(run / "stopped_delay.csv")))
    assert rows[0]["definition_status"] == "draft, not approved"


def test_unfilled_definitions_refused(run):
    d = yaml.safe_load((run / "definitions.yaml").read_text())
    d["stopped_speed_kmh"] = None
    (run / "definitions.yaml").write_text(yaml.safe_dump(d))
    with pytest.raises(ValueError, match="not filled in"):
        delay.Definitions.load(run / "definitions.yaml")


def test_full_chain(run):
    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900, signal_log=run / "signals.csv")
    veh = {r["track_id"]: float(r["stopped_delay_s"]) for r in csv.DictReader(open(run / "vehicle_delay.csv"))}
    assert veh["1"] == pytest.approx(20.0, abs=1.5)
    assert veh["2"] == 0.0
    d = list(csv.DictReader(open(run / "stopped_delay.csv")))[0]
    assert (d["n_vehicles"], d["n_stopped"]) == ("2", "1")
    q = list(csv.DictReader(open(run / "queue.csv")))
    assert float(q[0]["queue_length_m"]) == pytest.approx(10.0)  # green at 25 s: car 1 waiting at 10 m
    assert q[0]["queued_vehicles"] == "1"

    em_cfg = run / "emissions.yaml"
    em_cfg.write_text(yaml.safe_dump({"method_id": "idle_co2_v1",
                                      "class_to_category": {"car": {"idle_fuel": "car_petrol", "fuel": "petrol"}}}))
    emissions.run_emissions(run / "vehicle_delay.csv", em_cfg, 900)
    e = list(csv.DictReader(open(run / "emissions.csv")))[0]
    expected = veh["1"] / 3600 * 0.60 * 2.27193 * 1000
    assert float(e["value"]) == pytest.approx(expected, rel=1e-3)
    assert e["value_type"] == "estimated" and "source not checked" in e["source_status"]
    gaps = json.loads((run / "emissions.run.json").read_text())["parameters"]["gaps"]
    assert any("ARAI" in g for g in gaps)

    _write_csv(run / "interval_counts.csv",
               ["slot", "interval_start_s", "interval_end_s", "line_name", "line_type", "approach", "movement",
                "class", "count", "value_type"],
               [["peak", 0.0, 900.0, "N_arr", "arrival", "north", "through", "car", 150, "measured"],
                ["peak", 0.0, 900.0, "N_arr", "arrival", "north", "through", "two_wheeler", 100, "measured"]])
    ind_cfg = run / "indicators.yaml"
    ind_cfg.write_text(yaml.safe_dump({
        "pcu_table": "table_3_1", "class_to_pcu_row": {"car": "passenger_car", "two_wheeler": "motorcycle_scooter"},
        "volume_line_type": "arrival", "effective_green": "displayed_green",
        "approaches": {"north": {"width_m": 7.0, "signal_head": "N"}}}))
    indicators.run_indicators(run, ind_cfg, run / "signals.csv")
    ind = list(csv.DictReader(open(run / "approach_indicators.csv")))[0]
    # volume = (150 + 0.5*100) PCU in 15 min = 800 PCU/h; capacity = 30/60 * 525*7 = 1837.5
    assert float(ind["volume_pcu_h"]) == pytest.approx(800.0)
    assert float(ind["capacity_pcu_h"]) == pytest.approx(1837.5)
    assert float(ind["vc_ratio"]) == pytest.approx(800 / 1837.5, abs=1e-3)
    assert float(ind["max_queue_length_m"]) == pytest.approx(10.0)

    f = run / "congestion.yaml"
    f.write_text(yaml.safe_dump({"formula_version": "t", "approved": False, "indicators": [
        {"column": "vc_ratio", "normalisation": "reference", "reference": 1.0, "weight": 1.0}]}))
    congestion.run_congestion(run / "approach_indicators.csv", f)
    ci = list(csv.DictReader(open(run / "congestion_index.csv")))[0]
    assert float(ci["congestion_index"]) == pytest.approx(800 / 1837.5, abs=1e-3)
    assert ci["formula_status"] == "draft, not approved"


def test_congestion_weights_required(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump({"formula_version": "t", "approved": False, "indicators": [
        {"column": "vc_ratio", "normalisation": "reference", "reference": 1.0, "weight": None}]}))
    with pytest.raises(ValueError, match="weight not set"):
        congestion.load_formula(f)
    f.write_text(yaml.safe_dump({"formula_version": "t", "approved": False, "indicators": [
        {"column": "a", "normalisation": "minmax", "weight": 0.5}]}))
    with pytest.raises(ValueError, match="sum to"):
        congestion.load_formula(f)


def test_indicators_approach_filtering(tmp_path):
    f = tmp_path / "ind.yaml"
    f.write_text(yaml.safe_dump({
        "pcu_table": "table_3_1", "class_to_pcu_row": {}, "volume_line_type": "arrival",
        "effective_green": "displayed_green",
        "approaches": {
            "north": {"width_m": 7.0, "signal_head": "N"},
            "south": {"width_m": 5.0, "signal_head": None},      # incomplete -> auto-skipped
            "east": {"width_m": 7.0, "signal_head": "E", "enabled": False}, # explicitly disabled -> skipped
        }}))
    cfg = indicators.load_config(f)
    assert set(cfg["approaches"]) == {"north"}



def test_congestion_minmax_and_missing():
    rows = [{"d": "10"}, {"d": "30"}, {"d": ""}]
    out, notes = congestion.compute(rows, {"formula_version": "t", "approved": True, "indicators": [
        {"column": "d", "normalisation": "minmax", "weight": 1.0, "direction": "higher_is_worse"}]})
    assert [r["congestion_index"] for r in out] == [0.0, 1.0, ""]
    assert notes


def test_emission_class_without_category_is_a_gap():
    rows, gaps = emissions.estimate(
        [{"class": "tractor", "approach": "n", "zone_entry_s": "0", "stopped_delay_s": "5"}],
        {"method_id": "m", "class_to_category": {}}, __import__("pattom.register").register.Register.load(),
        "s", 900)
    assert rows == [] and any("tractor" in g for g in gaps)


REPORT_FORMULA = {"formula_version": "t", "approved": False,
                  "bands": [{"name": "light", "upper": 0.25}, {"name": "moderate", "upper": 0.5},
                            {"name": "heavy", "upper": 0.75}, {"name": "severe"}],
                  "indicators": [
                      {"column": "vc_ratio", "normalisation": "reference", "reference": 1.0, "weight": 1 / 3},
                      {"column": "max_queue_length_m", "normalisation": "capped_ratio",
                       "reference_column": "queue_space_m", "weight": 1 / 3},
                      {"column": "mean_stopped_delay_s", "normalisation": "capped_ratio",
                       "reference_column": "cycle_s", "weight": 1 / 3}]}


def test_congestion_report_formula_hand_check():
    # x1 = min(0.6, 1) = 0.6; x2 = 20/80 = 0.25; x3 = min(150/100, 1) = 1.0 (capped)
    rows = [{"approach": "north", "vc_ratio": "0.6", "max_queue_length_m": "20", "queue_space_m": "80",
             "mean_stopped_delay_s": "150", "cycle_s": "100"},
            {"approach": "east", "vc_ratio": "0.1", "max_queue_length_m": "5", "queue_space_m": "",
             "mean_stopped_delay_s": "10", "cycle_s": "100"}]
    out, notes = congestion.compute(rows, REPORT_FORMULA)
    assert float(out[0]["congestion_index"]) == pytest.approx((0.6 + 0.25 + 1.0) / 3, abs=1e-4)
    assert out[0]["congestion_band"] == "heavy"
    assert out[1]["congestion_index"] == "" and out[1]["congestion_band"] == ""   # missing L: gap, not filled
    assert notes


def test_congestion_sensitivity_and_band_validation(tmp_path):
    rows = [{"approach": "a", "vc_ratio": "0.9", "max_queue_length_m": "10", "queue_space_m": "100",
             "mean_stopped_delay_s": "20", "cycle_s": "100"},
            {"approach": "b", "vc_ratio": "0.4", "max_queue_length_m": "60", "queue_space_m": "100",
             "mean_stopped_delay_s": "70", "cycle_s": "100"}]
    sens = congestion.weight_sensitivity(rows, REPORT_FORMULA)
    assert {r["scenario"] for r in sens} >= {"baseline", "vc_ratio=0.5"}
    base = {r["approach"]: r["rank"] for r in sens if r["scenario"] == "baseline"}
    assert base == {"b": 1, "a": 2}     # b: (0.4+0.6+0.7)/3 beats a: (0.9+0.1+0.2)/3
    bad = dict(REPORT_FORMULA, bands=[{"name": "x", "upper": 0.8}, {"name": "y", "upper": 0.5}, {"name": "z"}])
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump(bad))
    with pytest.raises(ValueError):
        congestion.load_formula(f)


def test_mean_delay_over_counted_vehicles(run):
    d = yaml.safe_load((run / "definitions.yaml").read_text())
    d["approaches"]["north"]["counted_line"] = "N_in"
    (run / "definitions.yaml").write_text(yaml.safe_dump(d))
    with pytest.raises(ValueError, match="counting step"):
        delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900)
    header = ["time_s", "frame", "line_name", "track_id"]
    _write_csv(run / "crossings.csv", header, [[35, 350, "N_out", 1]])
    with pytest.raises(ValueError, match="no crossings"):
        delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900)
    # Five vehicles were counted, however many tracks the zone has; the 1000 s one belongs to the next interval.
    _write_csv(run / "crossings.csv", header, [[t, 10 * t, "N_in", i] for i, t in enumerate((5, 14, 35, 40, 50, 1000))])
    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900)
    total = sum(float(r["stopped_delay_s"]) for r in csv.DictReader(open(run / "vehicle_delay.csv")))
    row = list(csv.DictReader(open(run / "stopped_delay.csv")))[0]
    assert row["n_vehicles"] == "5"
    assert float(row["mean_stopped_delay_s"]) == pytest.approx(total / 5, abs=1e-3)


def test_free_left_from_a_shared_lane_can_be_left_out_of_vc(run):
    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900, signal_log=run / "signals.csv")
    fields = ["slot", "interval_start_s", "interval_end_s", "line_name", "line_type", "approach", "movement", "class", "count", "value_type"]
    _write_csv(run / "interval_counts.csv", fields, [["peak", 0.0, 900.0, "N_in", "entry", "north", m, "car", n, "measured"]
                                                      for m, n in (("through", 50), ("free_left", 20), ("unknown", 5))])
    cfg = {"pcu_table": "table_3_1", "class_to_pcu_row": {"car": "passenger_car"}, "volume_line_type": "entry",
           "effective_green": "displayed_green"}
    for extra, want in (({}, 75), ({"exclude_movements": ["free_left"]}, 55)):
        (run / "indicators.yaml").write_text(yaml.safe_dump({**cfg, "approaches": {"north": {"width_m": 7.0, "signal_head": "N", **extra}}}))
        indicators.run_indicators(run, run / "indicators.yaml", run / "signals.csv")
        assert float(next(csv.DictReader(open(run / "approach_indicators.csv")))["volume_pcu_h"]) == want * 4.0
    (run / "indicators.yaml").write_text(yaml.safe_dump({**cfg, "approaches": {"north": {"width_m": 7.0, "signal_head": "N", "exclude_movements": ["freeleft"]}}}))
    with pytest.raises(ValueError, match="freeleft"):  # a typing mistake must not count the free left again in silence
        indicators.run_indicators(run, run / "indicators.yaml", run / "signals.csv")


def test_short_last_interval_can_be_left_out(run):
    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900, signal_log=run / "signals.csv")
    fields = ["slot", "interval_start_s", "interval_end_s", "line_name", "line_type", "approach", "movement", "class", "count", "value_type"]
    _write_csv(run / "interval_counts.csv", fields, [["peak", a, b, "N_in", "entry", "north", "through", "car", 50, "measured"]
                                                      for a, b in ((0.0, 900.0), (900.0, 960.0))])
    cfg = {"pcu_table": "table_3_1", "class_to_pcu_row": {"car": "passenger_car"}, "volume_line_type": "entry",
           "effective_green": "displayed_green", "approaches": {"north": {"width_m": 7.0, "signal_head": "N"}}}
    for extra, want in (({}, 2), ({"min_interval_s": 900}, 1)):
        (run / "indicators.yaml").write_text(yaml.safe_dump({**cfg, **extra}))
        indicators.run_indicators(run, run / "indicators.yaml", run / "signals.csv")
        assert len(list(csv.DictReader(open(run / "approach_indicators.csv")))) == want


def test_same_basis_table_keeps_a_road_that_names_its_entry_line(run):
    from pattom.report import same_basis_rows

    delay.run_delay_queue(run / "tracks.csv", run / "definitions.yaml", 900, signal_log=run / "signals.csv")
    fields = ["slot", "interval_start_s", "interval_end_s", "line_name", "line_type", "approach", "movement", "class", "count", "value_type"]
    _write_csv(run / "interval_counts.csv", fields, [["peak", 0.0, 900.0, name, kind, "north", "through", "car", n, "measured"]
                                                      for name, kind, n in (("N_in", "entry", 90), ("N_stop", "stop_line", 50), ("N_left", "stop_line", 7))])
    (run / "congestion.yaml").write_text(yaml.safe_dump({"formula_version": "t", "approved": False, "indicators": [
        {"column": "vc_ratio", "normalisation": "reference", "reference": 1.0, "weight": 1.0}]}))
    cfg = {"pcu_table": "table_3_1", "class_to_pcu_row": {"car": "passenger_car"}, "volume_line_type": "entry",
           "effective_green": "displayed_green"}
    for lines, want in ((["N_in"], 57), (["N_in", "N_stop"], 50)):  # a stop line that is named still limits the count
        (run / "indicators.yaml").write_text(yaml.safe_dump({**cfg, "approaches": {"north": {"width_m": 7.0, "signal_head": "N", "volume_lines": lines}}}))
        rows, _ = same_basis_rows(run, run / "indicators.yaml", run / "signals.csv", run / "congestion.yaml")
        assert [(r["approach"], r["vehicles"], float(r["volume_pcu_h"])) for r in rows] == [("north", want, want * 4.0)]


def test_results_sheet_counts_each_period_and_warns_once_per_road(tmp_path, monkeypatch):
    """A full hour has four periods per road; each row shows its own vehicles, not the hour's total."""
    from pattom import congestion, indicators, report

    counts = ["slot,interval_start_s,interval_end_s,line_name,line_type,approach,movement,class,count,value_type"]
    counts += [f"s,{t},{t + 900},N_stop,stop_line,north,unknown,car,{n},measured" for t, n in ((0, 10), (900, 25))]
    (tmp_path / "interval_counts.csv").write_text("\n".join(counts) + "\n")
    (tmp_path / "crossings.csv").write_text("line_type,approach\n" + "exit,north\n" * 100)
    monkeypatch.setattr(indicators, "load_config", lambda p: {"approaches": {"north": {}}})
    monkeypatch.setattr(indicators, "build", lambda *a: [{"approach": "north", "interval_start_s": t, "interval_end_s": t + 900.0} for t in (0.0, 900.0)])
    monkeypatch.setattr(congestion, "load_formula", lambda p: {})
    monkeypatch.setattr(congestion, "compute", lambda rows, f: (rows, []))
    rows, warn = report.same_basis_rows(tmp_path, tmp_path / "i.yaml", tmp_path / "s.csv", tmp_path / "c.yaml")
    assert [r["vehicles"] for r in rows] == [10, 25]
    assert len(warn) == 1 and "35 vehicles" in warn[0]
    assert [report.period(r) for r in rows] == ["0 to 15 min", "15 to 30 min"]
