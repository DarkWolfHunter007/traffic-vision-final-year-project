import csv
import json
import shutil
import subprocess
from collections import Counter

import cv2
import numpy as np
import pytest
import yaml

from pattom import detection
from pattom.detection import DetectionConfig

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _cfg(**kw):
    base = dict(weights="models/x.pt", class_map={"car": "car", "motorcycle": "two_wheeler"},
                confidence_threshold=0.1, process_fps=10, ignore_labels=["person"])
    base.update(kw)
    return DetectionConfig(**base)


class FakeDetector:
    name = "fake"
    version = "0"

    def __init__(self, per_call):
        self.per_call = per_call
        self.calls = []

    def predict(self, image, imgsz):
        self.calls.append(image.shape)
        return self.per_call(image)


def test_unmapped_label_stops_the_run():
    with pytest.raises(ValueError, match="neither in class_map"):
        detection.map_labels([{"raw_label": "train"}], _cfg(), Counter())


def test_ignored_labels_are_counted_not_kept():
    ignored = Counter()
    out = detection.map_labels([{"raw_label": "person"}, {"raw_label": "car"}], _cfg(), ignored)
    assert [d["class"] for d in out] == ["car"]
    assert ignored == {"person": 1}


def test_tile_boxes_are_offset_and_merged():
    img = np.zeros((100, 200, 3), np.uint8)

    def predict(image):
        if image.shape[1] == 200:  # full frame: a weaker box for the same car
            return [(np.array([110, 20, 130, 40]), 0.4, "car")]
        return [(np.array([10, 10, 30, 30]), 0.9, "car")]  # tile at x=100, y=10

    dets = detection.detect_frame(img, _cfg(tiles=[[100, 10, 200, 100]]), FakeDetector(predict))
    assert len(dets) == 1
    assert dets[0]["pass"] == "tile0"
    assert list(dets[0]["xyxy"]) == [110, 20, 130, 40]


SLICING = {"region": [100, 0, 200, 100], "slice_px": [100, 100], "overlap": 0.2, "imgsz": 640, "merge": "nmm",
           "match_metric": "ios", "match_threshold": 0.5, "class_aware": True}


def test_slices_overlap_and_end_at_the_region_edge():
    # 100 px wide region, 40 px slices with 20 % overlap: steps of 32 px, the last slice moved back to end at 100
    assert detection.slice_boxes([0, 0, 100, 50], [40, 50], 0.2) == [[0, 0, 40, 50], [32, 0, 72, 50], [60, 0, 100, 50]]
    # a region smaller than a slice is one slice of the region's size
    assert detection.slice_boxes([10, 10, 30, 30], [64, 64], 0.2) == [[10, 10, 30, 30]]
    grid = detection.slice_boxes([0, 0, 3000, 1000], [1280, 720], 0.2)
    assert len(grid) == 6 and grid[-1] == [1720, 280, 3000, 1000]


def test_slice_boxes_are_offset_and_merged_with_the_full_frame():
    img = np.zeros((100, 200, 3), np.uint8)

    def predict(image):
        if image.shape[1] == 200:  # full frame: the whole car, and a motorcycle beside it
            return [(np.array([90, 20, 150, 60]), 0.5, "car"), (np.array([130, 30, 140, 45]), 0.6, "motorcycle")]
        # the slice starts at x=100 and cuts the car; it sees the cut part more surely
        return [(np.array([0, 20, 50, 60]), 0.8, "car")]

    fake = FakeDetector(predict)
    dets = detection.detect_frame(img, _cfg(slicing=SLICING), fake)
    assert [c[:2] for c in fake.calls] == [(100, 200), (100, 100)]
    by_label = {d["raw_label"]: d for d in dets}
    assert len(dets) == 2  # the cut car joins the whole car; the motorcycle is another class and stays
    assert by_label["car"]["pass"] == "slice0" and by_label["car"]["confidence"] == 0.8
    assert list(by_label["car"]["xyxy"]) == [90, 20, 150, 60]
    # plain NMS on the same boxes would keep only the cut part
    nms_cfg = _cfg(slicing={**SLICING, "merge": "nms"})
    car = next(d for d in detection.detect_frame(img, nms_cfg, FakeDetector(predict)) if d["raw_label"] == "car")
    assert list(car["xyxy"]) == [100, 20, 150, 60]


def test_slicing_settings_must_all_be_written(tmp_path):
    p = tmp_path / "d.yaml"
    base = {"weights": "models/x.pt", "class_map": {"car": "car"}, "confidence_threshold": 0.1, "process_fps": 10}
    p.write_text(yaml.safe_dump({**base, "slicing": {k: v for k, v in SLICING.items() if k != "match_threshold"}}))
    with pytest.raises(ValueError, match="slicing needs match_threshold"):
        DetectionConfig.load(p)
    p.write_text(yaml.safe_dump({**base, "slicing": {**SLICING, "merge": "wbf"}}))
    with pytest.raises(ValueError, match="merge must be nms or nmm"):
        DetectionConfig.load(p)
    p.write_text(yaml.safe_dump({**base, "slicing": SLICING}))
    cfg = DetectionConfig.load(p)
    assert cfg.slices() == [[100, 0, 200, 100]]
    assert detection.tiling_settings(cfg)["slicing"]["slices"] == [[100, 0, 200, 100]]
    assert detection.tiling_settings(_cfg()) is None


def test_weights_must_be_inside_models(tmp_path):
    with pytest.raises(ValueError, match="inside"):
        _cfg(weights=str(tmp_path / "x.pt")).weights_path()
    with pytest.raises(FileNotFoundError, match="nothing is downloaded"):
        _cfg(weights="models/does_not_exist.pt").weights_path()


def test_config_rejects_label_both_mapped_and_ignored(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(yaml.safe_dump(dict(weights="models/x.pt", class_map={"car": "car"}, ignore_labels=["car"],
                                     confidence_threshold=0.1, process_fps=10)))
    with pytest.raises(ValueError, match="both mapped and ignored"):
        DetectionConfig.load(p)


@needs_ffmpeg
def test_run_detection_writes_csv_and_metadata(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=30:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    fake = FakeDetector(lambda img: [(np.array([1, 2, 11, 12]), 0.8, "car"), (np.array([0, 0, 5, 5]), 0.5, "person")])
    out = detection.run_detection(video, "test", _cfg(), detector=fake, out_dir=tmp_path / "run")
    rows = list(csv.DictReader(open(out)))
    assert len(rows) == 10  # 30 fps processed at 10 fps
    assert rows[1]["frame"] == "3" and float(rows[1]["time_s"]) == pytest.approx(0.1)
    meta = json.loads((tmp_path / "run" / "detections.run.json").read_text())
    assert meta["stage"] == "C.detection"
    assert meta["parameters"]["ignored_label_counts"] == {"person": 10}
    assert meta["parameters"]["detector_passes_per_frame"] == 1 and meta["parameters"]["elapsed_s"] >= 0
    assert meta["tiling_settings"] is None
    # with slicing every processed frame is detected once whole and once per slice
    fake = FakeDetector(lambda img: [])
    slicing = {**SLICING, "region": [0, 0, 64, 48], "slice_px": [40, 48]}
    detection.run_detection(video, "test", _cfg(slicing=slicing), detector=fake, out_dir=tmp_path / "run2")
    meta = json.loads((tmp_path / "run2" / "detections.run.json").read_text())
    assert meta["parameters"]["detector_passes_per_frame"] == 3 and len(fake.calls) == 30
    assert meta["tiling_settings"]["slicing"]["slices"] == [[0, 0, 40, 48], [24, 0, 64, 48]]


def test_live_preview_never_stops_detection(tmp_path, monkeypatch):
    """A locked live_preview.jpg (the browser reading it on Windows) skips that frame instead of raising."""
    import numpy as np
    from pathlib import Path as _Path
    from pattom import detection

    def locked(self, target):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(_Path, "replace", locked)
    image = np.zeros((72, 128, 3), dtype=np.uint8)
    detection._write_live(tmp_path / "live_preview.jpg", image, [], 1, 10, 30.0)  # must not raise
    assert not (tmp_path / "live_preview.tmp.jpg").exists()


@needs_ffmpeg
def test_slices_can_be_drawn_on_a_frame(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    lines = tmp_path / "lines.yaml"
    lines.write_text(yaml.safe_dump({"lines": [{"name": "N_stop", "endpoints_px": [[10, 10], [100, 20]]}]}))
    slicing = {**SLICING, "region": [0, 0, 320, 90], "slice_px": [160, 90]}
    out = detection.draw_slices(video, _cfg(slicing=slicing), 1.0, tmp_path / "s.jpg", lines)
    assert cv2.imread(str(out)).shape == (180, 320, 3)
    with pytest.raises(ValueError, match="could not read a frame"):
        detection.draw_slices(video, _cfg(slicing=slicing), 99.0, tmp_path / "t.jpg")


@needs_ffmpeg
def test_a_stopped_run_carries_on_and_gives_the_same_file(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=2",
                    "-pix_fmt", "yuv420p", str(video)], check=True)

    def box(image):  # depends on the picture, so a wrong frame after resuming would show
        return [(np.array([1, 2, 30, float(image.mean())]), 0.9, "car"), (np.array([0, 0, 5, 5]), 0.5, "person")]

    whole = detection.run_detection(video, "test", _cfg(), detector=FakeDetector(box), out_dir=tmp_path / "a")
    real_init = detection.Partial.__init__
    monkeypatch.setattr(detection.Partial, "__init__", lambda self, d, k: real_init(self, d, k, every_s=0.0))
    calls = []

    def stops(image):
        calls.append(1)
        if len(calls) == 9:
            raise KeyboardInterrupt
        return box(image)

    with pytest.raises(KeyboardInterrupt):
        detection.run_detection(video, "test", _cfg(), detector=FakeDetector(stops), out_dir=tmp_path / "b")
    assert not (tmp_path / "b" / "detections.csv").exists()
    rest = FakeDetector(box)
    again = detection.run_detection(video, "test", _cfg(), detector=rest, out_dir=tmp_path / "b")
    assert again.read_bytes() == whole.read_bytes()
    assert len(rest.calls) == 20 - 8
    a, b = (json.loads((tmp_path / d / "detections.run.json").read_text())["parameters"] for d in "ab")
    assert b["resumed"] and a["ignored_label_counts"] == b["ignored_label_counts"] and a["frames_read"] == b["frames_read"]
    assert not (tmp_path / "b" / "detections.partial.json").exists()


def test_cut_boxes_are_dropped_and_close_bikes_stay_apart():
    img = np.zeros((400, 1000, 3), np.uint8)
    sl = dict(region=[100, 100, 900, 300], slice_px=[500, 200], overlap=0.2, imgsz=640, merge="nms", match_metric="iou",
              match_threshold=0.6, class_aware=True, cut_edge_px=4)
    a, b = [300, 150, 340, 210], [318, 152, 358, 212]  # two bikes side by side: IoU 0.36, smaller-box overlap 0.53
    car = [560, 150, 660, 200]  # crosses the first slice's right edge (x = 600)

    def predict(image):
        if image.shape[1] == 1000:
            return [(np.array(car, float), 0.6, "car")]
        x0 = 100 if not predict.calls else 400
        predict.calls += 1
        out = []
        for box, label in ((a, "motorcycle"), (b, "motorcycle"), (car, "car")):
            x1, x2 = max(box[0] - x0, 0), min(box[2] - x0, 500)
            if x2 > x1:
                out.append((np.array([x1, box[1] - 100, x2, box[3] - 100], float), 0.8, label))
        return out

    def found(**change):
        predict.calls = 0
        cfg = _cfg(slicing={**sl, **change})
        dets = detection.detect_frame(img, cfg, FakeDetector(predict))
        return sorted((d["raw_label"], [round(v) for v in d["xyxy"]]) for d in dets)

    assert found() == [("car", car), ("motorcycle", a), ("motorcycle", b)]
    joined = found(merge="nmm", match_metric="ios", match_threshold=0.5, cut_edge_px=None)
    assert [label for label, _ in joined].count("motorcycle") == 1
    with pytest.raises(ValueError, match="cut_edge_px"):
        detection.check_slicing({**sl, "cut_edge_px": 300})


def _stopped_run(tmp_path, monkeypatch):
    """A 2 s video, its full result, and a run in folder b that stopped after 8 of 20 frames."""
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=2",
                    "-pix_fmt", "yuv420p", str(video)], check=True)

    def box(image):
        return [(np.array([1, 2, 30, float(image.mean())]), 0.9, "car")]

    def stop_after(n):
        seen = []

        def predict(image):
            seen.append(1)
            if len(seen) > n:
                raise KeyboardInterrupt
            return box(image)
        return FakeDetector(predict)

    whole = detection.run_detection(video, "test", _cfg(), detector=FakeDetector(box), out_dir=tmp_path / "a")
    real_init = detection.Partial.__init__
    save_every = [0.0]
    monkeypatch.setattr(detection.Partial, "__init__", lambda self, d, k: real_init(self, d, k, every_s=save_every[0]))
    with pytest.raises(KeyboardInterrupt):
        detection.run_detection(video, "test", _cfg(), detector=stop_after(8), out_dir=tmp_path / "b")
    return video, whole, box, stop_after, save_every


def test_two_stopped_runs_with_different_settings_are_never_mixed(tmp_path, monkeypatch):
    video, whole, box, stop_after, save_every = _stopped_run(tmp_path, monkeypatch)
    save_every[0] = 1e9  # the second run stops before its first save
    with pytest.raises(KeyboardInterrupt):
        detection.run_detection(video, "test", _cfg(confidence_threshold=0.2), detector=stop_after(15), out_dir=tmp_path / "b")
    first_again = FakeDetector(box)
    out = detection.run_detection(video, "test", _cfg(), detector=first_again, out_dir=tmp_path / "b")
    assert len(first_again.calls) == 20  # from the start, not from the place the first run had reached
    assert out.read_bytes() == whole.read_bytes()


def test_a_stopped_run_starts_again_after_the_detection_code_changed(tmp_path, monkeypatch):
    video, whole, box, _, _ = _stopped_run(tmp_path, monkeypatch)
    monkeypatch.setattr(detection, "DETECTION_CODE", "another version")
    d = FakeDetector(box)
    assert detection.run_detection(video, "test", _cfg(), detector=d, out_dir=tmp_path / "b").read_bytes() == whole.read_bytes()
    assert len(d.calls) == 20
