"""Review corrections (src/pattom/corrections.py): saved apart from the originals, applied by the ground step."""

import csv
from pathlib import Path

import cv2
import numpy as np
import pytest

from pattom import corrections as corr


def write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "runs" / "test" / "clip"
    (d / "review").mkdir(parents=True)
    write_csv(d / "track_summary.csv", [
        {"track_id": "1", "majority_class": "car", "n_boxes": "5"},
        {"track_id": "2", "majority_class": "two_wheeler", "n_boxes": "3"},
        {"track_id": "3", "majority_class": "car", "n_boxes": "9"}])
    boxes = [{"frame": "0", "time_s": "0.0", "track_id": str(t), "class": c, "confidence": "0.9",
              "x1": str(x), "y1": "10", "x2": str(x + 20), "y2": "40"} for t, c, x in ((1, "car", 10), (2, "two_wheeler", 40), (3, "car", 70))]
    write_csv(d / "tracks.csv", boxes)
    write_csv(d / "review" / "review_flags.csv", [
        {"flag_id": str(t), "track_id": str(t), "reason": "low_confidence", "detail": "", "frame": "0", "time_s": "0.0",
         "class": "car", "confidence": "0.2", "x1": "0", "y1": "0", "x2": "1", "y2": "1", "crop": ""} for t in (1, 2)])
    return d, tmp_path / "labels" / "track_corrections.csv"


def test_save_replaces_and_logs_every_change(run):
    d, file = run
    corr.save(d, 1, "set_class", "truck", file=file)
    corr.save(d, 1, "set_class", "bus", file=file)
    assert corr.load("clip", file)[1]["new_class"] == "bus"
    corr.save(d, 1, "undo", file=file)
    assert corr.load("clip", file) == {}
    log = list(csv.DictReader(open(file.with_name("track_corrections_log.csv"), encoding="utf-8")))
    assert [r["action"] for r in log] == ["set_class", "set_class", "undo"]        # nothing is lost
    with pytest.raises(corr.CorrectionError):
        corr.save(d, 1, "set_class", "tank", file=file)
    with pytest.raises(corr.CorrectionError):
        corr.save(d, 99, "confirmed", file=file)


def test_apply_writes_a_corrected_summary_and_leaves_originals(run):
    d, file = run
    before = (d / "track_summary.csv").read_bytes(), (d / "tracks.csv").read_bytes()
    corr.save(d, 1, "set_class", "truck", file=file)
    corr.save(d, 2, "not_vehicle", file=file)
    n = corr.apply_to_run(d / "tracks_ground.csv", file)
    assert (n["reclassified"], n["removed"], n["confirmed"], n["not_applied_other_tracking_run"]) == (1, 1, 0, 0)
    rows = {r["track_id"]: r["majority_class"] for r in csv.DictReader(open(d / "track_summary_corrected.csv", encoding="utf-8"))}
    assert rows == {"1": "truck", "3": "car"}
    assert corr.summary_path(d).name == "track_summary_corrected.csv"
    assert (d / "corrections_applied.csv").is_file()
    assert before == ((d / "track_summary.csv").read_bytes(), (d / "tracks.csv").read_bytes())   # originals untouched
    corr.save(d, 1, "undo", file=file)
    corr.save(d, 2, "undo", file=file)
    corr.apply_to_run(d / "tracks_ground.csv", file)                                # an old decision never lingers
    assert corr.summary_path(d).name == "track_summary.csv"


def test_export_yolo_writes_images_and_labels_with_the_corrections(run, tmp_path):
    d, file = run
    video = tmp_path / "clip.mp4"
    vw = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 5, (100, 60))
    for _ in range(3):
        vw.write(np.zeros((60, 100, 3), np.uint8))
    vw.release()
    corr.save(d, 1, "set_class", "truck", file=file)
    corr.save(d, 2, "not_vehicle", file=file)
    out = tmp_path / "yolo"
    res = corr.export_yolo(d, video, out, file)
    assert res["images"] == 1 and res["boxes"] == 2 and res["reviewed_boxes"] == 1
    lines = (out / "labels" / "clip_f000000.txt").read_text(encoding="utf-8").split("\n")[:-1]
    assert len(lines) == 2                                                         # track 2 (not a vehicle) is left out
    cls_id, cx, cy, w, h = lines[0].split()
    assert int(cls_id) == corr.CLASSES.index("truck") and float(cx) == pytest.approx(0.2) and float(w) == pytest.approx(0.2)
    assert "names:" in (out / "data.yaml").read_text(encoding="utf-8")
    reviewed = {r["track_id"]: r["reviewed"] for r in csv.DictReader(open(out / "manifest.csv", encoding="utf-8"))}
    assert reviewed == {"1": "yes", "3": "no"}                                     # unchecked boxes are marked as such


def test_corrections_made_on_an_earlier_tracking_run_are_not_applied(run):
    d, file = run
    corr.save(d, 1, "set_class", "truck", file=file)
    assert corr.apply_to_run(d / "tracks_ground.csv", file)["reclassified"] == 1
    with open(d / "tracks.csv", "a", encoding="utf-8") as f:           # detection or tracking was rerun: new tracks.csv
        f.write("1,0.0,9,car,0.9,0,0,5,5\n")
    n = corr.apply_to_run(d / "tracks_ground.csv", file)
    assert n["reclassified"] == 0 and n["not_applied_other_tracking_run"] == 1
    assert corr.summary_path(d).name == "track_summary.csv"
