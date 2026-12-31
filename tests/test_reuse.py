"""Reusing an existing detections file only when its run record matches (src/pattom/reuse.py)."""

import json

import pytest
import yaml

from pattom import reuse
from pattom.detection import DetectionConfig, tiling_settings
from pattom.runmeta import sha256_file


@pytest.fixture
def setup(tmp_path, monkeypatch):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video bytes")
    weights = tmp_path / "w.pt"
    weights.write_bytes(b"weights")
    cfg = tmp_path / "det.yaml"
    cfg.write_text(yaml.safe_dump(dict(weights="models/w.pt", class_map={"car": "car"}, confidence_threshold=0.1, process_fps=15, imgsz=1280, half=False)))
    run = tmp_path / "runs" / "test" / "clip"
    run.mkdir(parents=True)
    (run / "detections.csv").write_text("frame,time_s,class\n0,0,car\n1,0.03,car\n", encoding="utf-8")
    meta = {"stage": "C.detection", "video_sha256": sha256_file(video), "model_name": "w.pt", "model_version": sha256_file(weights)[:16],
            "confidence_threshold": 0.1, "tiling_settings": None,
            "parameters": {"process_fps": 15, "imgsz": 1280, "half": False, "class_map": {"car": "car"}, "detections": 2}}
    (run / "detections.run.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(reuse, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(reuse, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(DetectionConfig, "weights_path", lambda self: weights)
    return video, cfg, run, meta


def params(cfg, **kw):
    return {"slot": "test", "config": str(cfg), "mode": "one_model", **kw}


def test_a_matching_file_is_reused(setup):
    video, cfg, run, _ = setup
    out, note = reuse.adopt_detections({"video": str(video)}, params(cfg))
    assert out == {"detections": str(run / "detections.csv")} and "not repeated" in note


def test_a_changed_setting_or_video_means_detect_again(setup, tmp_path):
    video, cfg, run, meta = setup
    cfg.write_text(yaml.safe_dump(dict(weights="models/w.pt", class_map={"car": "car"}, confidence_threshold=0.3, process_fps=15, imgsz=1280, half=False)))
    out, note = reuse.adopt_detections({"video": str(video)}, params(cfg))
    assert out is None and "confidence threshold differs" in note
    cfg.write_text(yaml.safe_dump(dict(weights="models/w.pt", class_map={"car": "car"}, confidence_threshold=0.1, process_fps=15, imgsz=1280, half=False)))
    video.write_bytes(b"another video")
    assert "different video" in reuse.adopt_detections({"video": str(video)}, params(cfg))[1]


def test_an_incomplete_file_is_never_reused(setup):
    video, cfg, run, _ = setup
    (run / "detections.csv").write_text("frame,time_s,class\n0,0,car\n", encoding="utf-8")   # a run stopped part-way
    out, note = reuse.adopt_detections({"video": str(video)}, params(cfg))
    assert out is None and "incomplete" in note


def test_two_model_modes_always_detect(setup):
    video, cfg, _, _ = setup
    assert reuse.adopt_detections({"video": str(video)}, params(cfg, mode="two_models")) == (None, "")


def test_changed_slicing_means_detect_again(setup):
    video, cfg, _, _ = setup
    slicing = {"region": [0, 0, 100, 100], "slice_px": [50, 50], "overlap": 0.2, "imgsz": 640, "merge": "nmm",
               "match_metric": "ios", "match_threshold": 0.5, "class_aware": True}
    cfg.write_text(yaml.safe_dump({"weights": "models/w.pt", "class_map": {"car": "car"}, "confidence_threshold": 0.1,
                                   "process_fps": 15, "imgsz": 1280, "half": False, "slicing": slicing}))
    out, note = reuse.adopt_detections({"video": str(video)}, params(cfg))
    assert out is None and "slicing settings differ" in note


def test_a_setting_that_is_not_used_does_not_stop_reuse(setup):
    """Runs made before cut_edge_px existed have no such key; leaving it out means the same as not using it."""
    video, cfg, run, meta = setup
    slicing = {"region": [0, 0, 100, 100], "slice_px": [50, 50], "overlap": 0.2, "imgsz": 640, "merge": "nmm",
               "match_metric": "ios", "match_threshold": 0.5, "class_aware": True}
    base = {"weights": "models/w.pt", "class_map": {"car": "car"}, "confidence_threshold": 0.1, "process_fps": 15, "imgsz": 1280, "half": False}
    cfg.write_text(yaml.safe_dump({**base, "slicing": slicing}))
    now = tiling_settings(DetectionConfig.load(cfg))
    old = {k: v for k, v in now["slicing"].items() if k != "cut_edge_px"}
    for recorded, reused in ((old, True), ({**old, "cut_edge_px": None}, True), ({**old, "cut_edge_px": 4}, False)):
        (run / "detections.run.json").write_text(json.dumps({**meta, "tiling_settings": {**now, "slicing": recorded}}), encoding="utf-8")
        out, note = reuse.adopt_detections({"video": str(video)}, params(cfg))
        assert (out is not None) == reused, note
