"""Stage C: detection (ARCHITECTURE section 3, FR-04, FR-05).

YOLO only detects. It writes boxes, classes and confidences per processed
frame; counting, delay and everything else happen later from tracks.

- Weights are read from ``models/`` and never downloaded automatically.
- Model labels are mapped to project classes by an explicit table. A label
  that is neither mapped nor listed as ignored stops the run.
- Optional tiles (e.g. the far arm) are detected at full resolution and merged
  with the full-frame pass before tracking (ARCHITECTURE section 12).
- Optional slicing (SAHI: Akyon, Altinuc and Temizel, "Slicing Aided Hyper
  Inference and Fine-tuning for Small Object Detection", ICIP 2022): a region
  is cut into overlapping slices, each detected on its own so small far
  vehicles are seen larger; the full-frame pass still runs, and all boxes are
  merged before tracking. Each slice is one more detector pass per frame.
- Input must be a constant-frame-rate copy, so time_s = frame / fps.
"""

from __future__ import annotations

import csv
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
import yaml

from pattom.boxes import greedy_merge, nms
from pattom.paths import MODELS, REPO_ROOT, RUNS
from pattom.runmeta import RunMetadata, sha256_file

DETECTION_FIELDS = ["frame", "time_s", "class", "raw_label", "confidence", "x1", "y1", "x2", "y2", "pass"]


@dataclass
class DetectionConfig:
    weights: str
    class_map: dict[str, str]
    confidence_threshold: float
    process_fps: float
    ignore_labels: list[str] = field(default_factory=list)
    merge_iou: float = 0.6
    imgsz: int = 1280
    half: bool = True
    device: str | None = None
    tiles: list[list[int]] = field(default_factory=list)
    tile_imgsz: int = 1280
    slicing: dict[str, Any] | None = None

    @classmethod
    def load(cls, path: Path) -> "DetectionConfig":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        missing = {"weights", "class_map", "confidence_threshold", "process_fps"} - data.keys()
        if missing:
            raise ValueError(f"{path}: missing {sorted(missing)}")
        cfg = cls(**data)
        overlap = set(cfg.class_map) & set(cfg.ignore_labels)
        if overlap:
            raise ValueError(f"labels both mapped and ignored: {sorted(overlap)}")
        for t in cfg.tiles:
            if len(t) != 4 or not (t[0] < t[2] and t[1] < t[3]):
                raise ValueError(f"tile must be [x1, y1, x2, y2] with x1<x2, y1<y2: {t}")
        if cfg.slicing is not None:
            check_slicing(cfg.slicing, path)
        return cfg

    def slices(self) -> list[list[int]]:
        """The slice boxes of the slicing region, or [] when slicing is off."""
        if not self.slicing:
            return []
        s = self.slicing
        return slice_boxes(s["region"], s["slice_px"], float(s["overlap"]))

    def weights_path(self) -> Path:
        p = Path(self.weights)
        p = p if p.is_absolute() else REPO_ROOT / p
        if MODELS.resolve() not in p.resolve().parents:
            raise ValueError(f"weights must be inside {MODELS}")
        if not p.exists():
            raise FileNotFoundError(f"{p} not found. Put the weights file in models/; nothing is downloaded.")
        return p


SLICING_KEYS = ("region", "slice_px", "overlap", "imgsz", "merge", "match_metric", "match_threshold", "class_aware")


def check_slicing(s: dict[str, Any], path: Path | str = "detection config") -> None:
    """Every slicing setting must be written in the config; none has a default."""
    missing = [k for k in SLICING_KEYS if s.get(k) is None]
    if missing:
        raise ValueError(f"{path}: slicing needs {', '.join(missing)}")
    r, sz = s["region"], s["slice_px"]
    if len(r) != 4 or not (0 <= r[0] < r[2] and 0 <= r[1] < r[3]):
        raise ValueError(f"{path}: slicing region must be [x1, y1, x2, y2] with x1<x2, y1<y2: {r}")
    if len(sz) != 2 or min(sz) <= 0:
        raise ValueError(f"{path}: slicing slice_px must be [width, height] in pixels: {sz}")
    if not 0 <= float(s["overlap"]) < 1:
        raise ValueError(f"{path}: slicing overlap must be from 0 to below 1: {s['overlap']}")
    if s["merge"] not in ("nms", "nmm"):
        raise ValueError(f"{path}: slicing merge must be nms or nmm: {s['merge']!r}")
    if s["match_metric"] not in ("iou", "ios"):
        raise ValueError(f"{path}: slicing match_metric must be iou or ios: {s['match_metric']!r}")
    if not 0 < float(s["match_threshold"]) < 1:
        raise ValueError(f"{path}: slicing match_threshold must be between 0 and 1: {s['match_threshold']}")


def slice_boxes(region: list[int], slice_px: list[int], overlap: float) -> list[list[int]]:
    """Overlapping slices covering region, left to right and top to bottom.

    Neighbouring slices share ``overlap`` of the slice size; the last slice in a row or column is moved back so
    it ends at the region's edge (as SAHI does). A region smaller than a slice gives slices of the region's size.
    """
    x1, y1, x2, y2 = (int(v) for v in region)
    w, h = min(int(slice_px[0]), x2 - x1), min(int(slice_px[1]), y2 - y1)
    step_x, step_y = max(1, w - int(overlap * w)), max(1, h - int(overlap * h))

    def starts(lo: int, hi: int, size: int, step: int) -> list[int]:
        out = list(range(lo, hi - size, step)) + [hi - size]
        return sorted(set(out))

    return [[x, y, x + w, y + h] for y in starts(y1, y2, h, step_y) for x in starts(x1, x2, w, step_x)]


class Detector(Protocol):
    name: str
    version: str

    def predict(self, image: np.ndarray, imgsz: int) -> list[tuple[np.ndarray, float, str]]:
        """Return (xyxy, confidence, raw_label) for one image."""


class UltralyticsDetector:
    """Wraps an Ultralytics YOLO model. Settings stay inside the repository."""

    def __init__(self, cfg: DetectionConfig):
        os.environ.setdefault("YOLO_CONFIG_DIR", str(REPO_ROOT / ".ultralytics"))
        from ultralytics import YOLO  # heavy import, only when detection runs

        path = cfg.weights_path()
        self._model = YOLO(str(path))
        self._cfg = cfg
        self.name = path.name
        self.version = sha256_file(path)[:16]

    def predict(self, image: np.ndarray, imgsz: int) -> list[tuple[np.ndarray, float, str]]:
        r = self._model.predict(
            image, imgsz=imgsz, conf=self._cfg.confidence_threshold, quantize=16 if self._cfg.half else None,
            device=self._cfg.device, verbose=False,
        )[0]
        names = r.names
        b = r.boxes
        return [
            (xyxy, float(c), names[int(k)])
            for xyxy, c, k in zip(b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy())
        ]


def detect_frame(image: np.ndarray, cfg: DetectionConfig, detector: Detector,
                 slices: list[list[int]] | None = None) -> list[dict[str, Any]]:
    """Full-frame pass plus tiles and slices, merged before tracking.

    With slicing, all boxes are merged with the slicing merge settings; with tiles only, by class-agnostic NMS.
    ``slices`` may be passed in so the slice grid is computed once per run.
    """
    boxes, scores, labels, passes = [], [], [], []
    for xyxy, conf, label in detector.predict(image, cfg.imgsz):
        boxes.append(np.asarray(xyxy, float)); scores.append(conf); labels.append(label); passes.append("full")
    for i, (x1, y1, x2, y2) in enumerate(cfg.tiles):
        crop = image[y1:y2, x1:x2]
        for xyxy, conf, label in detector.predict(crop, cfg.tile_imgsz):
            boxes.append(np.asarray(xyxy, float) + [x1, y1, x1, y1])
            scores.append(conf); labels.append(label); passes.append(f"tile{i}")
    sl = cfg.slices() if slices is None else slices
    for i, (x1, y1, x2, y2) in enumerate(sl):
        crop = image[y1:y2, x1:x2]
        for xyxy, conf, label in detector.predict(crop, int(cfg.slicing["imgsz"])):
            boxes.append(np.asarray(xyxy, float) + [x1, y1, x1, y1])
            scores.append(conf); labels.append(label); passes.append(f"slice{i}")
    if not boxes:
        return []
    arr = np.vstack(boxes)
    if sl:
        s = cfg.slicing
        kept = greedy_merge(arr, np.array(scores), labels, s["merge"], s["match_metric"], float(s["match_threshold"]),
                            bool(s["class_aware"]))
    elif cfg.tiles:
        kept = [(i, arr[i]) for i in nms(arr, np.array(scores), cfg.merge_iou)]
    else:
        kept = [(i, arr[i]) for i in range(len(boxes))]
    return [
        {"xyxy": box, "confidence": scores[i], "raw_label": labels[i], "pass": passes[i]}
        for i, box in kept
        if scores[i] >= cfg.confidence_threshold
    ]


def tiling_settings(cfg: DetectionConfig) -> dict[str, Any] | None:
    """What the run record keeps about tiles and slices (None when both are off)."""
    if not cfg.tiles and not cfg.slicing:
        return None
    out: dict[str, Any] = {"tiles": cfg.tiles, "tile_imgsz": cfg.tile_imgsz, "merge_iou": cfg.merge_iou}
    if cfg.slicing:
        out["slicing"] = {**{k: cfg.slicing[k] for k in SLICING_KEYS}, "slices": cfg.slices()}
    return out


def map_labels(dets: list[dict[str, Any]], cfg: DetectionConfig, ignored: Counter) -> list[dict[str, Any]]:
    out = []
    for d in dets:
        label = d["raw_label"]
        if label in cfg.class_map:
            out.append({**d, "class": cfg.class_map[label]})
        elif label in cfg.ignore_labels:
            ignored[label] += 1
        else:
            raise ValueError(
                f"model label {label!r} is neither in class_map nor in ignore_labels; "
                "decide how to treat it in the detection config"
            )
    return out


CLASS_COLOURS = {"car": (246, 130, 59), "two_wheeler": (129, 185, 16), "bus": (68, 68, 239),
                 "auto_rickshaw": (11, 158, 245), "truck": (246, 92, 139)}


def _write_live(path: Path, image, dets: list[dict], frame: int, total: int, fps: float,
                regions: list[list[int]] | None = None) -> None:
    """A downscaled copy of the current frame with its boxes (and slice or tile outlines), for the editor's
    live view. Display only; never an input to any stage."""
    scale = 1280 / image.shape[1] if image.shape[1] > 1280 else 1.0
    view = cv2.resize(image, None, fx=scale, fy=scale) if scale != 1.0 else image.copy()
    for x1, y1, x2, y2 in regions or []:
        cv2.rectangle(view, (int(x1 * scale), int(y1 * scale)), (int(x2 * scale) - 1, int(y2 * scale) - 1),
                      (200, 200, 200), 1)
    for d in dets:
        x1, y1, x2, y2 = (int(float(v) * scale) for v in d["xyxy"])
        col = CLASS_COLOURS.get(d["class"], (212, 182, 6))
        cv2.rectangle(view, (x1, y1), (x2, y2), col, 2)
        cv2.putText(view, f"{d['class']} {d['confidence']:.2f}", (x1, max(12, y1 - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, col, 1, cv2.LINE_AA)
    cv2.putText(view, f"frame {frame}/{total}  t={frame / fps:.1f}s  boxes={len(dets)}", (10, 24),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
    # The picture is for display only. On Windows the browser may be reading the file at this moment,
    # so a failed swap is retried briefly and then the frame is skipped; it must never stop detection.
    import time

    tmp = path.with_suffix(".tmp.jpg")
    try:
        cv2.imwrite(str(tmp), view, [cv2.IMWRITE_JPEG_QUALITY, 80])
        for _ in range(5):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                time.sleep(0.05)
    except OSError:
        pass
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def draw_slices(video: Path, cfg: DetectionConfig, at_s: float, out: Path, lines_yaml: Path | None = None) -> Path:
    """One frame with the tiles and slices drawn (and the counting lines, if given), to place the slicing region
    before a long run. Needs no GPU. For checking only; the picture shows the road, so do not share it."""
    cap = cv2.VideoCapture(str(video))
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, at_s * 1000)
        ok, image = cap.read()
    finally:
        cap.release()
    if not ok:
        raise ValueError(f"could not read a frame at {at_s} s from {video}")
    view = image.copy()
    if lines_yaml is not None and Path(lines_yaml).is_file():
        for ln in (yaml.safe_load(Path(lines_yaml).read_text(encoding="utf-8")) or {}).get("lines") or []:
            (x1, y1), (x2, y2) = ln["endpoints_px"]
            cv2.line(view, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 4)
    boxes = [(f"tile{i}", t) for i, t in enumerate(cfg.tiles)] + [(f"slice{i}", t) for i, t in enumerate(cfg.slices())]
    for name, (x1, y1, x2, y2) in boxes:
        cv2.rectangle(view, (x1, y1), (x2 - 1, y2 - 1), (0, 255, 255), 3)
        cv2.putText(view, name, (x1 + 8, y1 + 40), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 255, 255), 3, cv2.LINE_AA)
    note = f"{1 + len(boxes)} detector passes per processed frame (1 full frame + {len(boxes)} tiles/slices)"
    cv2.putText(view, note, (20, image.shape[0] - 30), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (255, 255, 255), 4, cv2.LINE_AA)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(out), view, [cv2.IMWRITE_JPEG_QUALITY, 85]):
        raise OSError(f"could not write {out}")
    return out


def run_detection(video: Path, slot: str, cfg: DetectionConfig, detector: Detector | None = None,
                  out_dir: Path | None = None, live: bool = False) -> Path:
    """Detect on a prepared (CFR) video. Writes detections.csv and run metadata.
    With live=True it also refreshes live_preview.jpg (boxes drawn) and prints
    progress lines, so the editor can show what is happening."""
    import time
    from pattom.prepare import probe

    info = probe(video)
    if info.is_vfr:
        raise ValueError(f"{video} is variable frame rate; prepare it first (pattom cfr)")
    fps = info.r_frame_rate
    stride = max(1, round(fps / cfg.process_fps))
    detector = detector or UltralyticsDetector(cfg)
    out_dir = out_dir or RUNS / slot / video.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "detections.csv"
    ignored: Counter = Counter()
    cap = cv2.VideoCapture(str(video))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    live_path = out_dir / "live_preview.jpg"
    last_live = 0.0
    frame = n_processed = n_dets = 0
    slices = cfg.slices()
    outlines = [*cfg.tiles, *slices]
    started = time.time()
    try:
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(DETECTION_FIELDS)
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                if frame % stride == 0:
                    dets = map_labels(detect_frame(image, cfg, detector, slices), cfg, ignored)
                    if live and time.time() - last_live > 0.7:
                        last_live = time.time()
                        _write_live(live_path, image, dets, frame, total, fps, outlines)
                        pct = f" ({100 * frame / total:.0f}%)" if total else ""
                        print(f"detect: frame {frame}/{total}{pct}, {len(dets)} box(es), {n_dets} so far", flush=True)
                    for d in dets:
                        x1, y1, x2, y2 = (round(float(v), 2) for v in d["xyxy"])
                        w.writerow([frame, round(frame / fps, 4), d["class"], d["raw_label"],
                                    round(d["confidence"], 4), x1, y1, x2, y2, d["pass"]])
                        n_dets += 1
                    n_processed += 1
                frame += 1
    finally:
        cap.release()
    elapsed = time.time() - started
    RunMetadata(
        slot=slot,
        stage="C.detection",
        video_file=str(video),
        video_sha256=sha256_file(video),
        fps=fps,
        width=info.width,
        height=info.height,
        model_name=detector.name,
        model_version=detector.version,
        confidence_threshold=cfg.confidence_threshold,
        tiling_settings=tiling_settings(cfg),
        parameters={"process_fps": cfg.process_fps, "frame_stride": stride, "imgsz": cfg.imgsz,
                    "half": cfg.half, "class_map": cfg.class_map, "frames_read": frame,
                    "frames_processed": n_processed, "detections": n_dets,
                    "ignored_label_counts": dict(ignored), "detector_passes_per_frame": 1 + len(outlines),
                    "elapsed_s": round(elapsed, 1),
                    "s_per_processed_frame": round(elapsed / n_processed, 4) if n_processed else None},
    ).write(out_dir / "detections.run.json")
    return out
