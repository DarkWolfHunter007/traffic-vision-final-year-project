import csv
import json
import shutil
import subprocess

import numpy as np
import pytest
import yaml

from pattom import signal_reader as sr
from pattom.graph import GraphError, load_graph, validate_graph
from pattom.graph.nodes import NODE_TYPES
from pattom.paths import REPO_ROOT

FPS = 5.0


def _scores(pattern, fps=FPS, noise_every=0):
    """Lamp scores for a list of (state, seconds); lit lamps score 40, dark ones 2."""
    out = {c: [] for c in sr.COLOURS}
    k = 0
    for state, secs in pattern:
        for _ in range(round(secs * fps)):
            flicker = noise_every and k % noise_every == 0
            for c in sr.COLOURS:
                out[c].append(40.0 if c == state and not flicker else 2.0)
            k += 1
    return {c: np.array(v) for c, v in out.items()}


def test_otsu_separates_two_groups_and_flags_one_group():
    thr, sep = sr.otsu(np.array([1, 2, 1, 2, 30, 31, 29, 30], float))
    assert 2 <= thr < 29 and sep > 0.9
    assert sr.otsu(np.full(10, 5.0))[1] == 0.0


def test_lamp_changes_found_within_a_sample_despite_flicker():
    pattern = [("red", 10), ("green", 10), ("amber", 4), ("red", 6)]
    raw, info = sr.lamp_states(_scores(pattern, noise_every=7), 0.5, "S")
    assert info["green"]["separation"] > 0.9
    changes = sr.states_to_changes(sr.smooth(raw, 5), FPS, 1.5)
    assert [s for _, s in changes] == ["red", "green", "amber", "red"]
    for (t, _), want in zip(changes, (0, 10, 20, 24)):
        assert abs(t - want) <= 2 / FPS  # a flicker frame next to a change can move it by one sample


def test_short_flash_is_noise_and_unknown_gap_splits_in_the_middle():
    states = ["red"] * 20 + ["green"] * 3 + ["red"] * 20 + [None] * 10 + ["green"] * 20
    changes = sr.states_to_changes(states, FPS, 1.5)
    assert [s for _, s in changes] == ["red", "green"]
    assert changes[1][0] == pytest.approx((42 + 53) / 2 / FPS)


def test_unknown_start_is_not_a_change():
    changes = sr.states_to_changes([None] * 5 + ["green"] * 20 + ["red"] * 20, FPS, 1.5)
    assert [s for _, s in changes] == ["red"]


def test_lamp_that_never_changes_stops_the_run():
    scores = _scores([("red", 10), ("green", 10)])
    scores["amber"] = np.full_like(scores["red"], 3.0)
    with pytest.raises(ValueError, match="amber lamp"):
        sr.lamp_states(scores, 0.5, "S")


def test_traffic_streams_become_greens():
    times = [1, 2, 4, 6] + [50] + [100, 102, 103, 106, 108, 110] + [200, 201, 203, 204, 206]
    changes = sr.traffic_greens(times, max_gap_s=6, min_vehicles=4, start_offset_s=-1, end_offset_s=2, video_end_s=208)
    # the first stream starts with the video and the last one runs to its end: no change there
    assert changes == [(8.0, "red"), (99.0, "green"), (112.0, "red"), (199.0, "green")]
    # a lull of 12 s inside a green is not a red when reds are known to last longer
    lull = [100, 101, 103, 104, 106, 118, 119, 121, 122, 124, 300]
    assert sr.traffic_greens(lull, 6, 4, 0, 0, 400) == [(100.0, "green"), (106.0, "red"), (118.0, "green"),
                                                         (124.0, "red")]
    assert sr.traffic_greens(lull, 6, 4, 0, 0, 400, min_red_s=30) == [(100.0, "green"), (124.0, "red")]
    # four vehicles slipping through in 2 s are not a green
    stray = [100, 104, 108, 112, 116, 120] + [160, 160.5, 161, 162] + [240, 244, 248, 252, 256]
    assert sr.traffic_greens(stray, 6, 4, 0, 0, 400, min_red_s=30, min_green_s=10) == [
        (100.0, "green"), (120.0, "red"), (240.0, "green"), (256.0, "red")]


def test_traffic_head_can_read_a_named_line():
    def row(t, name, kind, approach, movement="unknown"):
        return {"time_s": str(t), "line_name": name, "line_type": kind, "approach": approach, "movement": movement}

    rows = [row(1, "E_stop", "stop_line", "east"), row(2, "E_exit", "exit", "east"),
            row(3, "E_stop", "stop_line", "east", "left"), row(4, "W_stop", "stop_line", "west"),
            row(5, "E_arrival", "arrival", "east")]
    # default: the approach's stop line only
    assert sr.traffic_times(rows, {"approach": "east"}) == [1.0, 3.0]
    assert sr.traffic_times(rows, {"approach": "east", "movements": ["left"]}) == [3.0]
    # a named line replaces the stop line
    assert sr.traffic_times(rows, {"approach": "east", "line": "E_exit"}) == [2.0]
    with pytest.raises(ValueError, match="E_exti.*no crossings"):
        sr.traffic_times(rows, {"approach": "east", "line": "E_exti"}, "E")


def test_sequence_green_follows_two_other_heads():
    w = [(0.0, "green"), (30.0, "red"), (140.0, "green"), (170.0, "red")]
    s = [(0.0, "red"), (56.0, "green"), (95.0, "amber"), (99.0, "red"), (194.0, "green"), (231.0, "amber")]
    n = sr.sequence_greens(w, s, 1.5, 2.0)
    assert n == [(31.5, "green"), (97.0, "red"), (171.5, "green"), (233.0, "red")]


def test_config_checks(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text(yaml.safe_dump({"heads": {"S": {"source": "camera"}}}))
    with pytest.raises(ValueError, match="lamps, traffic, sequence or fixed_cycle"):
        sr.ReaderConfig.load(p)
    p.write_text(yaml.safe_dump({"heads": {"S": {"source": "lamps", "lamps": {"red": [1, 1, 5, 5], "green": [1, 6, 5, 9]}}}}))
    with pytest.raises(ValueError, match="head_box"):
        sr.ReaderConfig.load(p)
    p.write_text(yaml.safe_dump({"heads": {"S": {"source": "lamps", "head_box": [0, 0, 10, 10],
                                                 "lamps": {"red": [1, 1, 5, 5], "green": [1, 6, 5, 12]}}}}))
    with pytest.raises(ValueError, match="inside head_box"):
        sr.ReaderConfig.load(p)
    p.write_text(yaml.safe_dump({"heads": {"S": {"source": "lamps", "head_box": [0, 0, 10, 10],
                                                 "lamps": {"red": [1, 1, 5, 5], "green": [1, 6, 5, 9]}}}}))
    with pytest.raises(ValueError, match="needs"):
        sr.ReaderConfig.load(p)
    p.write_text(yaml.safe_dump({"heads": {"E": {"source": "traffic", "approach": "east"}}}))
    with pytest.raises(ValueError, match="max_gap_s"):
        sr.ReaderConfig.load(p)
    ex = sr.ReaderConfig.load(REPO_ROOT / "configs" / "signal_reader.example.yaml")
    assert ex.heads["S"]["source"] == "lamps" and ex.heads["N"]["source"] == "sequence"


def test_match_offset_finds_a_shifted_head():
    rng = np.random.default_rng(1)
    region = rng.uniform(0, 255, (40, 50)).astype(np.float32)
    template = region[10:30, 10:40].copy()
    shifted = np.roll(np.roll(region, 2, axis=0), -3, axis=1)
    dx, dy, score = sr.match_offset(shifted, template, 10, (0, 0), 5)
    assert (dx, dy) == (-3, 2) and score > 0.99


def test_arrow_head_is_red_while_dark():
    scores = _scores([("red", 5), ("green", 5), ("red", 5)])
    raw, _ = sr.lamp_states({"green": scores["green"]}, 0.5, "S_left")
    assert sr.states_to_changes(raw, FPS, 1.5) == [(0.0, "red"), (4.9, "green"), (9.9, "red")]


def _make_video(path, seconds, plan, size=(64, 48), fps=10, shift_at=35, shift=(2, 1)):
    """A small video: a dark signal head at (4..20, 4..36) with a red lamp at (8..16, 8..16) and a green
    lamp at (8..16, 24..32) on a grey road; the camera sways by `shift` pixels from `shift_at` seconds."""
    w, h = size
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                             "-r", str(fps), "-i", "-", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", str(path)],
                            stdin=subprocess.PIPE)
    for k in range(int(seconds * fps)):
        t = k / fps
        img = np.full((h, w, 3), 130, np.uint8)
        img[:, 30:34] = 200  # a lane line, so the picture is not flat
        img[4:36, 4:20] = 25
        state = next(s for t0, s in reversed(plan) if t >= t0)
        img[8:16, 8:16] = (230, 30, 30) if state == "red" else (45, 45, 45)
        img[24:32, 8:16] = (30, 220, 120) if state == "green" else (45, 45, 45)
        if t >= shift_at:
            img = np.roll(np.roll(img, shift[1], axis=0), shift[0], axis=1)
        proc.stdin.write(img.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_whole_run_on_a_small_video(tmp_path, monkeypatch):
    video = tmp_path / "clip.mp4"
    plan = [(0, "red"), (10, "green"), (20, "red"), (40, "green"), (50, "red"), (70, "green")]
    _make_video(video, 75, plan)
    run_dir = tmp_path / "test" / "clip"
    run_dir.mkdir(parents=True)
    with open(run_dir / "crossings.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_s", "frame", "line_name", "line_type", "approach", "track_id", "class", "direction", "movement"])
        for k, t in enumerate([22, 24, 26, 27, 29, 52, 53, 55, 58, 61, 62]):
            w.writerow([t, 0, "E_stop", "stop_line", "east", k, "car", "l->r", "unknown"])
    cfg = tmp_path / "reader.yaml"
    cfg.write_text(yaml.safe_dump({
        "sample_fps": 5, "smooth_s": 1.0, "min_state_s": 1.5, "min_separation": 0.5, "sway_px": 3, "max_drift_px": 4,
        "heads": {"S": {"source": "lamps", "head_box": [4, 4, 20, 36],
                        "lamps": {"red": [8, 8, 16, 16], "green": [8, 24, 16, 32]}},
                  "E": {"source": "traffic", "approach": "east", "max_gap_s": 6, "min_vehicles": 4}}}))
    out = sr.run_signal_reader(video, run_dir, cfg)
    log = {}
    for r in csv.DictReader(out.read_text().splitlines()):
        log.setdefault(r["signal_head"], []).append((float(r["time_s"]), r["state"], r["source"]))
    s = [(t, st) for t, st, _ in log["S"]]
    assert [st for _, st in s] == ["red", "green", "red", "green", "red", "green"]
    for (t, _), (want, _) in zip(s[1:], plan[1:]):
        assert abs(t - want) <= 0.3
    assert log["E"] == [(22.0, "green", "traffic"), (29.0, "red", "traffic"), (52.0, "green", "traffic"),
                        (62.0, "red", "traffic")]
    summary = {r["signal_head"]: r for r in csv.DictReader((run_dir / "signal_summary.csv").read_text().splitlines())}
    assert summary["S"]["value_type"] == "measured" and summary["E"]["value_type"] == "estimated"
    assert int(summary["S"]["cycles"]) == 2
    assert float(summary["S"]["min_cycle_s"]) == pytest.approx(30, abs=0.4)
    assert float(summary["S"]["max_cycle_s"]) == pytest.approx(30, abs=0.4)
    meta = json.loads((run_dir / "signal_reader.run.json").read_text())
    assert meta["stage"] == "F.signal_reader" and meta["parameters"]["heads"]["S"]["source"] == "lamps"
    assert meta["parameters"]["heads"]["S"]["head_moved_px"] == {"dx_min": 0, "dx_max": 2, "dy_min": 0, "dy_max": 1}

    manual = tmp_path / "hand.csv"
    manual.write_text("time_s,signal_head,state\n10.3,S,green\n20,S,red\n39.5,S,green\n")
    rows = sr.compare_logs(out, manual)
    assert all(r["auto_s"] is not None and abs(r["difference_s"]) <= 0.8 for r in rows)

    # a second run reuses the lamp readings, and reads the video again once a lamp box changes
    first = out.read_bytes()

    def no_decode(*args):
        raise AssertionError("the video was decoded again")

    monkeypatch.setattr(sr, "sample_heads", no_decode)
    assert sr.run_signal_reader(video, run_dir, cfg).read_bytes() == first
    cfg.write_text(cfg.read_text().replace("sway_px: 3", "sway_px: 2"))
    with pytest.raises(AssertionError, match="decoded again"):
        sr.run_signal_reader(video, run_dir, cfg)


def test_graph_signal_reader_feeds_later_boxes():
    t = NODE_TYPES["signal_reader"]
    assert [p.type for p in t.outputs] == ["signal_log"]
    for name in ("delay_queue", "indicators", "results_report", "alternatives"):
        port = next(p for p in NODE_TYPES[name].inputs if p.name == "signal_log")
        assert port.optional
    spec = load_graph(REPO_ROOT / "configs" / "graphs" / "pattom.example.yaml")
    validate_graph(spec)  # optional signal log inputs may stay unconnected
    spec["nodes"]["signals"] = {"type": "signal_reader"}
    spec["edges"] += [{"from": "cfr.video", "to": "signals.video"}, {"from": "count.counts", "to": "signals.counts"},
                      {"from": "signals.signal_log", "to": "indicators.signal_log"}]
    order = validate_graph(spec)
    assert order.index("count") < order.index("signals") < order.index("indicators")
    spec["edges"].append({"from": "signals.signal_log", "to": "indicators.counts"})
    with pytest.raises(GraphError):
        validate_graph(spec)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_find_lamps_from_a_short_hand_log(tmp_path):
    video = tmp_path / "clip.mp4"
    _make_video(video, 40, [(0, "red"), (10, "green"), (20, "red"), (30, "green")], shift_at=999)
    hand = tmp_path / "hand.csv"
    hand.write_text("time_s,signal_head,state\n0,S,red\n10,S,green\n20,S,red\n30,S,green\n")
    found = sr.find_lamps(video, hand, 40, fps=2)
    red, green = found["S"]["red"], found["S"]["green"]
    assert red[0] <= 8 and red[2] >= 16 and red[1] <= 8 and red[3] >= 16 and red[3] <= 24
    assert green[1] >= 16 and green[3] >= 32


def _fixed_case(cycle=100.0, wobble=0.0):
    """Ten cycles: S green 0-30, amber 30-34; E 34-60 with amber to 64; N from 64 until S's red. Every vehicle
    crosses 2 s after its lamp allows it. The video starts 20 s before the second green of S."""
    s_log = [(0.0, "red")]
    for k in range(10):
        g = 20.0 + k * cycle + (wobble if k == 5 else 0)
        s_log += [(g, "green"), (g + 30, "amber"), (g + 34, "red")]
    rng = np.random.default_rng(3)

    def stream(start, length, vehicles):
        t = [20.0 + k * cycle + start + 2 + x for k in range(-1, 10) for x in rng.uniform(0, length, vehicles)]
        return [x for x in t if 0 < x < 1010]

    times = {"S_in": stream(0, 32, 50), "E_in": stream(34, 27, 40), "N_in": stream(64, 68, 95)}
    base = {"source": "fixed_cycle", "cycle_from": "S", "cycle_line": "S_in", "max_cycle_misfit_s": 0.5}
    heads = {"E": {**base, "line": "E_in", "ends_when_starts": "N"}, "N": {**base, "line": "N_in", "ends_with": "S"}}
    return heads, {"S": s_log}, times


def test_fixed_cycle_heads_are_read_from_all_cycles_together():
    heads, log, times = _fixed_case()
    got, notes = sr.fixed_cycle_greens(heads, log, times, 1010.0)
    assert notes["E"]["start_phase_s"] == pytest.approx(34, abs=0.6)
    assert notes["N"]["start_phase_s"] == pytest.approx(64, abs=0.6)
    assert notes["E"]["green_s"] == pytest.approx(26, abs=0.9)   # until N starts, less the amber
    assert notes["N"]["green_s"] == pytest.approx(66, abs=0.6)   # runs into S's green and ends with it
    assert notes["N"]["start_phase_sd_s"] < 0.6
    assert got["N"][0] == (0.0, "green") and got["E"][0] == (0.0, "red")  # the state in which the video starts
    assert [s for _, s in got["E"][1:4]] == ["green", "amber", "red"]


def test_fixed_cycle_refuses_a_signal_that_is_not_constant():
    heads, log, times = _fixed_case(wobble=4.0)
    with pytest.raises(ValueError, match="not constant"):
        sr.fixed_cycle_greens(heads, log, times, 1010.0)


def test_a_green_already_on_at_the_start_is_not_a_change(tmp_path, monkeypatch):
    rec = {"scores": {"green": np.r_[np.full(50, 9.0), np.zeros(100), np.full(50, 9.0)], "red": np.r_[np.zeros(50), np.full(100, 9.0), np.zeros(50)]},
           "dx": [0], "dy": [0], "match": [1.0]}
    monkeypatch.setattr(sr, "lamp_samples", lambda *a: {"S": rec})
    cfg = sr.ReaderConfig(5.0, 1.0, 1.5, 0.5, {"S": {"source": "lamps", "head_box": [0, 0, 9, 9], "lamps": {}}}, 3, 9)
    log, _ = sr.read_signals(tmp_path / "v.mp4", None, cfg, 40.0)
    assert [s for _, s in log["S"]] == ["red", "green"] and log["S"][0][0] > 0


def test_saved_lamp_readings_are_not_used_after_the_reading_code_changed(tmp_path, monkeypatch):
    video, store, reads = tmp_path / "v.mp4", tmp_path / "lamp_samples.json", []
    video.write_bytes(b"video")
    heads = {"S": {"source": "lamps", "head_box": [0, 0, 9, 9], "lamps": {"red": [1, 1, 3, 3]}}}
    cfg = sr.ReaderConfig(5.0, 1.0, 1.5, 0.5, heads, 3, 9)

    def sample(*args):
        reads.append(1)
        return {"S": {"scores": {"red": np.array([1.0, 2.0], np.float32)}, "dx": [0, 0], "dy": [0, 0], "match": [1.0, 1.0]}}

    monkeypatch.setattr(sr, "sample_heads", sample)
    for _ in range(2):
        sr.lamp_samples(video, heads, cfg, store)
    assert len(reads) == 1
    monkeypatch.setattr(sr, "LAMP_CODE", "another version")
    sr.lamp_samples(video, heads, cfg, store)
    assert len(reads) == 2


def test_smoothing_gives_the_same_answer_every_run():
    """A tied vote keeps the sample's own state; a set would pick one at random from run to run."""
    for k in range(40):
        a, b = f"first{k}", f"second{k}"
        assert sr.smooth([a, b], 3) == [a, b]
    assert sr.smooth(["red", None, "green"], 3) == ["red", "red", "green"]
