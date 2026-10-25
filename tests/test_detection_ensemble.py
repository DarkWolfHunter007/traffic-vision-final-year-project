"""Two-detector option on the detect box (src/pattom/detection_ensemble.py)."""

import csv
import json
import shutil
import subprocess

import numpy as np
import pytest
import yaml

from pattom.detection import DetectionConfig
from pattom.detection_ensemble import EnsembleSettings, fuse, run_detection_ensemble

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
SETTINGS = EnsembleSettings([1.0, 1.0], 0.5, {"auto_rickshaw": 2})


def det(box, conf, label, cls):
    return {"xyxy": np.array(box, float), "confidence": conf, "raw_label": label, "class": cls, "pass": "full"}


def test_boxes_both_models_agree_on_score_higher_than_a_box_only_one_found():
    both = fuse([[det([0, 0, 10, 10], 0.6, "car", "car")], [det([0, 0, 10, 10], 0.4, "Sedan", "car")]], SETTINGS, 0.0)
    assert len(both) == 1 and both[0]["pass"] == "both" and both[0]["confidence"] == pytest.approx(0.5)
    one = fuse([[det([0, 0, 10, 10], 0.6, "car", "car")], []], SETTINGS, 0.0)
    assert one[0]["pass"] == "model1" and one[0]["confidence"] == pytest.approx(0.3)        # the other model's 0 pulls it down


def test_a_less_confident_model_is_weighed_by_its_weight():
    s = EnsembleSettings([3.0, 1.0], 0.5, {})
    f = fuse([[det([0, 0, 10, 10], 0.8, "car", "car")], [det([0, 0, 10, 10], 0.2, "Sedan", "car")]], s, 0.0)
    assert f[0]["confidence"] == pytest.approx((3 * 0.8 + 1 * 0.2) / 4)


def test_auto_rickshaw_comes_from_the_model_that_can_name_it():
    f = fuse([[det([0, 0, 10, 10], 0.7, "car", "car")], [det([1, 1, 11, 11], 0.5, "Three-wheeler", "auto_rickshaw")]], SETTINGS, 0.0)
    assert len(f) == 1 and f[0]["class"] == "auto_rickshaw" and f[0]["pass"] == "both"
    # without authority the larger weighted vote wins
    g = fuse([[det([0, 0, 10, 10], 0.7, "car", "car")], [det([1, 1, 11, 11], 0.5, "Three-wheeler", "auto_rickshaw")]],
             EnsembleSettings([1.0, 1.0], 0.5, {}), 0.0)
    assert g[0]["class"] == "car"


def test_far_apart_boxes_stay_separate_and_low_scores_are_dropped():
    f = fuse([[det([0, 0, 10, 10], 0.9, "car", "car")], [det([50, 50, 60, 60], 0.9, "Sedan", "car")]], SETTINGS, 0.0)
    assert len(f) == 2
    assert fuse([[det([0, 0, 10, 10], 0.2, "car", "car")], []], SETTINGS, 0.2) == []


def test_fusion_settings_have_no_defaults(tmp_path):
    p = tmp_path / "e.yaml"
    p.write_text("model_weights: [null, null]\nfusion_iou: null\nclass_authority: {auto_rickshaw: 2}\n")
    with pytest.raises(ValueError, match="open decisions"):
        EnsembleSettings.load(p)
    p.write_text("model_weights: [1, 1]\nfusion_iou: 0.5\nclass_authority: {auto_rickshaw: 2}\n")
    assert EnsembleSettings.load(p).fusion_iou == 0.5
    p.write_text("model_weights: [1, 1]\nfusion_iou: 1.5\n")
    with pytest.raises(ValueError, match="between 0 and 1"):
        EnsembleSettings.load(p)


def test_the_single_model_cache_key_is_unchanged_by_the_new_settings():
    from pattom.graph.engine import compute_cache_key

    old = {"slot": "t", "config": "configs/detection.example.yaml"}
    new = {**old, "mode": "one_model", "config2": "configs/detection_uvh26.yaml", "ensemble": "configs/detection_ensemble.example.yaml"}
    inp = {"video": "no_such.mp4"}
    assert compute_cache_key("detect", inp, old) == compute_cache_key("detect", inp, new)
    assert compute_cache_key("detect", inp, {**new, "mode": "two_models"}) != compute_cache_key("detect", inp, new)
    assert compute_cache_key("detect", inp, {**new, "mode": "second_only"}) != compute_cache_key("detect", inp, new)


class Fake:
    def __init__(self, name, boxes):
        self.name, self.version, self.boxes = name, "0", boxes

    def predict(self, image, imgsz):
        return self.boxes


@needs_ffmpeg
def test_run_writes_fused_detections_and_records_both_models(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    c1 = DetectionConfig(weights="models/a.pt", class_map={"car": "car"}, confidence_threshold=0.1, process_fps=10)
    c2 = DetectionConfig(weights="models/b.pt", class_map={"Three-wheeler": "auto_rickshaw"}, confidence_threshold=0.1, process_fps=10)
    out = run_detection_ensemble(video, "test", c1, c2, SETTINGS, Fake("a", [(np.array([1, 2, 11, 12]), 0.6, "car")]),
                                 Fake("b", [(np.array([1, 2, 11, 12]), 0.4, "Three-wheeler")]), out_dir=tmp_path / "run")
    rows = list(csv.DictReader(open(out)))
    assert len(rows) == 10 and rows[0]["class"] == "auto_rickshaw" and rows[0]["pass"] == "both"
    meta = json.loads((tmp_path / "run" / "detections.run.json").read_text())
    assert meta["model_name"] == "ensemble(a+b)" and meta["parameters"]["ensemble"]["boxes_by_source"] == {"both": 10}


def test_checker_keeps_the_primary_result_and_only_adds_statuses():
    from pattom.detection_ensemble import check_boxes

    primary = [det([0, 0, 10, 10], 0.8, "Hatchback", "car"), det([20, 0, 30, 10], 0.7, "Three-wheeler", "auto_rickshaw"),
               det([40, 0, 50, 10], 0.6, "Truck", "truck"), det([60, 0, 70, 10], 0.5, "Sedan", "car")]
    checker = [det([0, 0, 10, 10], 0.9, "car", "car"), det([20, 0, 30, 10], 0.9, "car", "car"),
               det([40, 0, 50, 10], 0.9, "car", "car"), det([100, 0, 110, 10], 0.9, "bus", "bus")]
    out, notes = check_boxes(primary, checker, SETTINGS)
    assert [d["class"] for d in out] == ["car", "auto_rickshaw", "truck", "car"]                  # the primary's classes stand
    assert [d["confidence"] for d in out] == [0.8, 0.7, 0.6, 0.5]                                   # and its confidences
    assert [d["pass"] for d in out] == ["agree", "box_only", "disagree", "unconfirmed"]
    assert [(n["kind"], n["checker_class"]) for n in notes] == [("disagree", "car"), ("missed_by_primary", "bus")]


@needs_ffmpeg
def test_checked_run_writes_notes_and_records_the_checker_weight_as_zero(tmp_path):
    from pattom.detection_ensemble import run_detection_checked

    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    c1 = DetectionConfig(weights="models/a.pt", class_map={"Truck": "truck"}, confidence_threshold=0.1, process_fps=10)
    c2 = DetectionConfig(weights="models/b.pt", class_map={"car": "car"}, confidence_threshold=0.1, process_fps=10)
    out = run_detection_checked(video, "test", c1, c2, SETTINGS, Fake("uvh", [(np.array([1, 2, 11, 12]), 0.6, "Truck")]),
                                Fake("coco", [(np.array([1, 2, 11, 12]), 0.9, "car")]), out_dir=tmp_path / "run")
    rows = list(csv.DictReader(open(out)))
    assert len(rows) == 10 and rows[0]["class"] == "truck" and rows[0]["pass"] == "disagree"
    assert len(list(csv.DictReader(open(tmp_path / "run" / "checker_notes.csv")))) == 10
    meta = json.loads((tmp_path / "run" / "detections.run.json").read_text())
    assert meta["parameters"]["checker"]["weight_in_result"] == 0 and meta["model_name"] == "uvh (checked by coco)"


def test_review_flags_tracks_where_the_checking_model_disagreed(tmp_path):
    from pattom import review

    rows = [{"frame": str(f), "time_s": str(f / 30), "track_id": "7", "class": "truck", "confidence": "0.9",
             "x1": "0", "y1": "0", "x2": "10", "y2": "10"} for f in range(6)]
    with open(tmp_path / "tracks.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(tmp_path / "checker_notes.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["frame", "time_s", "kind", "primary_class", "checker_class", "checker_confidence", "x1", "y1", "x2", "y2"])
        w.writeheader()
        for fr in range(4):
            w.writerow({"frame": fr, "time_s": fr / 30, "kind": "disagree", "primary_class": "truck", "checker_class": "car",
                        "checker_confidence": 0.9, "x1": 0, "y1": 0, "x2": 10, "y2": 10})
    p = {"low_confidence": 0.1, "edge_margin_px": 0, "min_boxes": 1, "random_tracks": 0, "seed": 1, "models_disagree_min": 3}
    flags = review.find_flags(tmp_path / "tracks.csv", 100, 100, 1.0, p)
    assert [(f["track_id"], f["reason"]) for f in flags if f["reason"] == "models_disagree"] == [(7, "models_disagree")]
    assert review.find_flags(tmp_path / "tracks.csv", 100, 100, 1.0, {**p, "models_disagree_min": 0}) == [] or \
        all(f["reason"] != "models_disagree" for f in review.find_flags(tmp_path / "tracks.csv", 100, 100, 1.0, {**p, "models_disagree_min": 0}))
