import csv

import pytest

from pattom.count_check import compare
from pattom.graph import calibration as calib


def test_count_check(tmp_path):
    m = tmp_path / "manual.csv"
    m.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N,car,10\n0,60,N,bus,2\n")
    a = tmp_path / "interval_counts.csv"
    a.write_text("slot,interval_start_s,interval_end_s,line_name,line_type,approach,movement,class,count,value_type\n"
                 "s,0,60,N,arrival,north,unknown,car,9,measured\ns,60,120,N,arrival,north,unknown,car,50,measured\n")
    rows = {(r["line_name"], r["class"]): r for r in csv.DictReader(open(compare(m, a)))}
    assert rows[("N", "car")]["error_pct"] == "-10.0"
    assert rows[("N", "bus")]["automatic"] == "0"
    assert rows[("ALL", "ALL")]["manual"] == "12"


def test_signal_log_save_checks_and_backs_up(tmp_path, monkeypatch):
    monkeypatch.setattr(calib, "SIGNAL_LOG", tmp_path / "signal_log.csv")
    (tmp_path / "signal_log.csv").write_text("time_s,signal_head,state\n0,N,green\n")
    with pytest.raises(calib.CalibrationError, match="twice"):
        calib.save_signal_log([{"time_s": 0, "signal_head": "N", "state": "green"},
                               {"time_s": 5, "signal_head": "N", "state": "green"}])
    r = calib.save_signal_log([{"time_s": 0, "signal_head": "N", "state": "green"},
                               {"time_s": 50, "signal_head": "N", "state": "amber"},
                               {"time_s": 53, "signal_head": "N", "state": "red"},
                               {"time_s": 120, "signal_head": "N", "state": "green"}])
    assert r["complete_cycles"] == {"N": 1}
    assert (tmp_path / "signal_log.csv.bak").is_file()


def test_count_check_keeps_each_line_to_its_own_times(tmp_path):
    m, a = tmp_path / "manual.csv", tmp_path / "interval_counts.csv"
    head = "interval_start_s,interval_end_s,line_name,class,count\n"
    m.write_text(head + "0,300,N_in,car,10\n300,600,S_in,car,20\n")  # one road watched at a time
    a.write_text(head + "0,300,N_in,car,10\n300,600,N_in,car,11\n0,300,S_in,car,21\n300,600,S_in,car,20\n")
    rows = {r["line_name"]: (r["automatic"], r["error_pct"]) for r in csv.DictReader(open(compare(m, a)))}
    assert rows == {"N_in": ("10", "0.0"), "S_in": ("20", "0.0"), "ALL": ("30", "0.0")}


def test_count_check_gives_a_total_for_each_road(tmp_path):
    """"Within 10 %" is judged per road, so every road needs its own total."""
    m = tmp_path / "manual.csv"
    m.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N,car,10\n0,60,N,bus,2\n0,60,S,car,20\n")
    a = tmp_path / "interval_counts.csv"
    a.write_text("interval_start_s,interval_end_s,line_name,class,count\n0,60,N,car,9\n0,60,S,car,25\n")
    rows = [(r["line_name"], r["class"], r["manual"], r["automatic"], r["error_pct"]) for r in csv.DictReader(open(compare(m, a)))]
    assert ("N", "ALL", "12", "9", "-25.0") in rows and ("S", "ALL", "20", "25", "25.0") in rows
    assert rows[-1] == ("ALL", "ALL", "32", "34", "6.2")
