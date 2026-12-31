import csv
import json

import numpy as np
import pytest

from pattom.tracking import ByteTracker, TrackerConfig, run_tracking

CFG = TrackerConfig(high_thresh=0.5, low_thresh=0.1, new_track_thresh=0.6, match_iou=0.2,
                    low_match_iou=0.5, track_buffer_s=1.0)


def _box(x):
    return [x, 50, x + 40, 80]


def test_two_vehicles_keep_their_ids():
    t = ByteTracker(CFG, fps=10)
    ids = []
    for f in range(20):
        out = t.update(f, np.array([_box(10 + 5 * f), _box(300 - 5 * f)]), np.array([0.9, 0.9]), ["car", "bus"])
        ids.append(dict((j, tid) for tid, j in out))
    assert all(d == ids[0] for d in ids[:12])  # same ids until the boxes meet
    assert len(set(ids[0].values())) == 2


def test_low_confidence_box_keeps_track_alive():
    t = ByteTracker(CFG, fps=10)
    seen = set()
    for f in range(15):
        score = 0.3 if 5 <= f < 9 else 0.9  # partly hidden for four frames
        for tid, _ in t.update(f, np.array([_box(10 + 4 * f)]), np.array([score]), ["car"]):
            seen.add(tid)
    assert seen == {1}


def test_track_survives_short_gap_and_drops_after_buffer():
    t = ByteTracker(CFG, fps=10)
    for f in range(5):
        t.update(f, np.array([_box(10 + 4 * f)]), np.array([0.9]), ["car"])
    for f in range(5, 8):  # 3 missed frames < 10-frame buffer
        t.update(f, np.zeros((0, 4)), np.array([]), [])
    out = t.update(8, np.array([_box(10 + 4 * 8)]), np.array([0.9]), ["car"])
    assert out == [(1, 0)]
    for f in range(9, 21):
        t.update(f, np.zeros((0, 4)), np.array([]), [])
    assert t.tracks == []


def test_run_tracking_files(tmp_path):
    det = tmp_path / "detections.csv"
    with open(det, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame", "time_s", "class", "raw_label", "confidence", "x1", "y1", "x2", "y2", "pass"])
        for step in range(10):
            frame = step * 2
            cls = "car" if step != 4 else "truck"
            w.writerow([frame, frame / 20, cls, cls, 0.9, *_box(10 + 5 * step), "full"])
    det.with_suffix(".run.json").write_text(json.dumps({
        "fps": 20, "parameters": {"frame_stride": 2}, "slot": "test", "video_file": "v.mp4",
        "video_sha256": "x", "width": 640, "height": 480, "model_name": "fake", "model_version": "0",
        "confidence_threshold": 0.1, "tiling_settings": None}))
    run_tracking(det, CFG)
    rows = list(csv.DictReader(open(tmp_path / "tracks.csv")))
    assert {r["track_id"] for r in rows} == {"1"} and len(rows) == 10
    summary = list(csv.DictReader(open(tmp_path / "track_summary.csv")))
    assert summary[0]["majority_class"] == "car"
    assert summary[0]["class_changes"] == "2"
    assert json.loads((tmp_path / "tracks.run.json").read_text())["tracker"] == "bytetrack"


def test_config_rejects_bad_thresholds(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("high_thresh: 0.1\nlow_thresh: 0.5\nnew_track_thresh: 0.6\nmatch_iou: 0.2\n"
                 "low_match_iou: 0.5\ntrack_buffer_s: 1\n")
    with pytest.raises(ValueError):
        TrackerConfig.load(p)


def test_two_boxes_on_one_vehicle_give_one_track(tmp_path):
    from dataclasses import replace

    det = tmp_path / "detections.csv"
    rows = ["frame,time_s,class,raw_label,confidence,x1,y1,x2,y2,pass"]
    for i in range(10):
        x = 100 + 3 * i
        rows += [f"{i},{i / 10},car,Hatchback,0.9,{x},100,{x + 80},160,full",
                 f"{i},{i / 10},truck,LCV,0.7,{x + 2},101,{x + 81},161,full",  # the same vehicle
                 f"{i},{i / 10},car,Sedan,0.8,{x + 40},100,{x + 120},160,full"]  # its neighbour, IoU 1/3
    det.write_text("\n".join(rows) + "\n", encoding="utf-8")
    meta = dict(slot="t", video_file="v", video_sha256="0", fps=10, width=640, height=480, model_name="m",
                model_version="0", confidence_threshold=0.1, tiling_settings=None, parameters={"frame_stride": 1})
    det.with_suffix(".run.json").write_text(json.dumps(meta), encoding="utf-8")

    def tracked(cfg):
        run_tracking(det, cfg)
        with open(tmp_path / "track_summary.csv", newline="", encoding="utf-8") as f:
            return sorted(r["majority_class"] for r in csv.DictReader(f))

    assert tracked(CFG) == ["car", "car", "truck"]
    assert tracked(replace(CFG, one_box_iou=0.6)) == ["car", "car"]
    assert json.loads((tmp_path / "tracks.run.json").read_text())["parameters"]["double_boxes_dropped"] == 10


def test_an_oversized_box_around_a_bus_is_dropped():
    from dataclasses import replace

    from pattom.tracking import drop_outer_boxes

    ONES = np.ones(4)
    cfg = replace(CFG, inner_box_classes=["bus"], inner_box_ios=0.9, inner_box_min_iou=0.2)
    boxes = np.array([[0, 0, 918, 769], [75, 0, 773, 514], [900, 0, 1500, 500], [100, 100, 180, 200]], float)
    assert drop_outer_boxes(boxes, ["bus", "bus", "bus", "bus"], ONES, cfg) == [1, 2, 3]  # the tiny box inside is not a reason
    assert drop_outer_boxes(boxes, ["car", "car", "car", "car"], ONES, cfg) == [0, 1, 2, 3]
    assert drop_outer_boxes(boxes[[0, 3]], ["bus", "bus"], ONES, cfg) == [0, 1]
    twice = np.array([[927, 719, 1845, 1488], [1215, 815, 2133, 1584]], float)  # the fixed-size box, two times
    assert drop_outer_boxes(twice, ["truck", "bus"], np.array([0.5, 0.66]), replace(cfg, inner_box_classes=["bus", "truck"])) == [1]


def test_detections_are_read_one_frame_at_a_time(tmp_path):
    from pattom.tracking import _read_detections

    det = tmp_path / "detections.csv"
    det.write_text("frame,class\n2,car\n2,bus\n8,car\n", encoding="utf-8")
    got = [(f, [r["class"] for r in rows]) for f, rows in _read_detections(det, 2)]
    assert got == [(0, []), (2, ["car", "bus"]), (4, []), (6, []), (8, ["car"])]  # empty frames still step the tracker
    det.write_text("frame,class\n", encoding="utf-8")
    assert list(_read_detections(det, 2)) == []
    det.write_text("frame,class\n4,car\n2,car\n", encoding="utf-8")
    with pytest.raises(ValueError, match="frame order"):
        list(_read_detections(det, 2))
