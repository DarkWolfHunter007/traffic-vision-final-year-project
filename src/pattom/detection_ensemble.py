"""Stage C with two detectors (an option on the detect box): run both on the same frame and fuse their boxes.

The single-detector path stays as it is in detection.py. This module is only used when the detect box is set
to "two models".

Fusion (weighted box fusion, per processed frame):
1. Each model's boxes are mapped to the project classes with its own config.
2. Boxes from different models whose overlap (IoU) reaches ``fusion_iou`` form one cluster. A cluster holds at
   most one box per model. The fused box is the confidence-weighted average of its members.
3. Fused confidence = sum(weight_m x confidence_m) / sum(weight_m), where a model that did not see the box counts
   as confidence 0. So a box both models agree on scores higher than one only a single model found, and a model
   that is less sure pulls the score down.
4. Class: a class listed in ``class_authority`` (for example auto_rickshaw, which only UVH-26 can say) is taken when
   its model says it. Otherwise the class with the larger weighted vote wins.

Weights, fusion_iou and the authority table are open decisions (O7). They have no defaults: the config must set them.

Primary and checker (run_detection_checked): one model's boxes and classes are the output with full weight; the other
model has no weight in them and only cross-checks. Each primary box gets a status in the ``pass`` column:
agree (a checker box overlaps and has the same class), disagree (overlaps with another class), box_only (the checker
sees something there but cannot name this class, e.g. auto_rickshaw), unconfirmed (the checker sees nothing).
Checker boxes that overlap no primary box are written to checker_notes.csv as missed_by_primary, and disagreements
are written there too, so the review step can flag tracks where the models disagree.
"""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from pattom.detection import (DETECTION_FIELDS, DetectionConfig, Detector, UltralyticsDetector, _write_live, detect_frame,
                              map_labels, tiling_settings)
from pattom.paths import RUNS
from pattom.runmeta import RunMetadata, sha256_file

CLASSES = ("two_wheeler", "auto_rickshaw", "car", "bus", "truck")


@dataclass
class EnsembleSettings:
    model_weights: list[float]
    fusion_iou: float
    class_authority: dict[str, int]

    @classmethod
    def load(cls, path: Path, need_weights: bool = True) -> "EnsembleSettings":
        """need_weights=False is for primary-and-checker mode, which only needs fusion_iou (the overlap that counts as the same box)."""
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        keys = ("model_weights", "fusion_iou") if need_weights else ("fusion_iou",)
        empty = [k for k in keys if data.get(k) in (None, [], [None, None])]
        if need_weights and not empty and any(w is None for w in (data.get("model_weights") or [])):
            empty = ["model_weights"]
        if empty:
            raise ValueError(f"{path}: not set yet: {', '.join(empty)}. These are open decisions (O7); fill them in.")
        w = [float(x) for x in data["model_weights"]] if need_weights else [1.0, 1.0]
        if len(w) != 2 or any(x <= 0 for x in w):
            raise ValueError(f"{path}: model_weights needs two numbers above zero (model 1, model 2)")
        iou = float(data["fusion_iou"])
        if not 0 < iou < 1:
            raise ValueError(f"{path}: fusion_iou must be between 0 and 1")
        auth = {str(k): int(v) for k, v in (data.get("class_authority") or {}).items()}
        for k, v in auth.items():
            if k not in CLASSES or v not in (1, 2):
                raise ValueError(f"{path}: class_authority {k}: {v} must name a project class and model 1 or 2")
        return cls(w, iou, auth)


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def fuse(per_model: list[list[dict[str, Any]]], settings: EnsembleSettings, min_confidence: float) -> list[dict[str, Any]]:
    """per_model[m] holds the mapped detections (xyxy, confidence, raw_label, class) of model m."""
    w, n_models = settings.model_weights, len(per_model)
    items = sorted(((d["confidence"], m, d) for m, ds in enumerate(per_model) for d in ds), key=lambda t: -t[0])
    clusters: list[dict[str, Any]] = []
    for _, m, d in items:
        best, best_iou = None, settings.fusion_iou
        for c in clusters:
            if m in c["members"]:
                continue
            v = _iou(c["box"], np.asarray(d["xyxy"], float))
            if v >= best_iou:
                best, best_iou = c, v
        if best is None:
            clusters.append({"members": {m: d}, "box": np.asarray(d["xyxy"], float)})
            continue
        best["members"][m] = d
        ws = {k: w[k] * x["confidence"] for k, x in best["members"].items()}
        best["box"] = sum(ws[k] * np.asarray(x["xyxy"], float) for k, x in best["members"].items()) / sum(ws.values())
    out = []
    for c in clusters:
        members = c["members"]
        score = sum(w[m] * d["confidence"] for m, d in members.items()) / sum(w)
        if score < min_confidence:
            continue
        cls = _decide_class(members, settings, w)
        out.append({"xyxy": c["box"], "confidence": round(float(score), 4), "class": cls,
                    "raw_label": "|".join(f"m{m + 1}:{d['raw_label']}" for m, d in sorted(members.items())),
                    "pass": "both" if len(members) == n_models else f"model{next(iter(members)) + 1}"})
    return out


def _decide_class(members: dict[int, dict[str, Any]], settings: EnsembleSettings, w: list[float]) -> str:
    for cls, idx in settings.class_authority.items():
        d = members.get(idx - 1)
        if d is not None and d["class"] == cls:
            return cls
    votes: Counter = Counter()
    for m, d in members.items():
        votes[d["class"]] += w[m] * d["confidence"]
    return max(votes, key=lambda k: votes[k])


def run_detection_ensemble(video: Path, slot: str, cfg1: DetectionConfig, cfg2: DetectionConfig, settings: EnsembleSettings,
                           det1: Detector | None = None, det2: Detector | None = None, out_dir: Path | None = None,
                           live: bool = False) -> Path:
    """Like detection.run_detection, with two detectors fused frame by frame. Frame rate and image size come from model 1's config."""
    import time

    from pattom.prepare import probe

    info = probe(video)
    if info.is_vfr:
        raise ValueError(f"{video} is variable frame rate; prepare it first (pattom cfr)")
    fps = info.r_frame_rate
    stride = max(1, round(fps / cfg1.process_fps))
    det1 = det1 or UltralyticsDetector(cfg1)
    det2 = det2 or UltralyticsDetector(cfg2)
    out_dir = out_dir or RUNS / slot / video.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "detections.csv"
    ignored = [Counter(), Counter()]
    seen = Counter()
    import cv2

    cap = cv2.VideoCapture(str(video))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    live_path = out_dir / "live_preview.jpg"
    last_live = 0.0
    frame = n_processed = n_dets = 0
    try:
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(DETECTION_FIELDS)
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                if frame % stride == 0:
                    per_model = [map_labels(detect_frame(image, cfg1, det1), cfg1, ignored[0]),
                                 map_labels(detect_frame(image, cfg2, det2), cfg2, ignored[1])]
                    dets = fuse(per_model, settings, cfg1.confidence_threshold)
                    if live and time.time() - last_live > 0.7:
                        last_live = time.time()
                        _write_live(live_path, image, dets, frame, total, fps)
                        pct = f" ({100 * frame / total:.0f}%)" if total else ""
                        print(f"detect: frame {frame}/{total}{pct}, {len(dets)} box(es) from two models, {n_dets} so far", flush=True)
                    for d in dets:
                        x1, y1, x2, y2 = (round(float(v), 2) for v in d["xyxy"])
                        w.writerow([frame, round(frame / fps, 4), d["class"], d["raw_label"], round(d["confidence"], 4), x1, y1, x2, y2, d["pass"]])
                        n_dets += 1
                        seen[d["pass"]] += 1
                    n_processed += 1
                frame += 1
    finally:
        cap.release()
    RunMetadata(
        slot=slot,
        stage="C.detection",
        video_file=str(video),
        video_sha256=sha256_file(video),
        fps=fps,
        width=info.width,
        height=info.height,
        model_name=f"ensemble({det1.name}+{det2.name})",
        model_version=f"{det1.version}+{det2.version}",
        confidence_threshold=cfg1.confidence_threshold,
        tiling_settings={"models": [tiling_settings(cfg1), tiling_settings(cfg2)]}
        if (cfg1.tiles or cfg1.slicing or cfg2.tiles or cfg2.slicing) else None,
        parameters={"process_fps": cfg1.process_fps, "frame_stride": stride, "imgsz": cfg1.imgsz, "frames_read": frame,
                    "frames_processed": n_processed, "detections": n_dets,
                    "ensemble": {"model_weights": settings.model_weights, "fusion_iou": settings.fusion_iou,
                                 "class_authority": settings.class_authority,
                                 "boxes_by_source": dict(seen),
                                 "models": [{"name": det1.name, "class_map": cfg1.class_map, "ignored_label_counts": dict(ignored[0])},
                                            {"name": det2.name, "class_map": cfg2.class_map, "ignored_label_counts": dict(ignored[1])}]},
                    "class_map": {**cfg1.class_map, **cfg2.class_map}},
    ).write(out_dir / "detections.run.json")
    return out


NOTE_FIELDS = ["frame", "time_s", "kind", "primary_class", "checker_class", "checker_confidence", "x1", "y1", "x2", "y2"]


def check_boxes(primary: list[dict[str, Any]], checker: list[dict[str, Any]], settings: EnsembleSettings) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Statuses for the primary boxes (output unchanged except `pass`) and notes about the checker's extra or different boxes."""
    notes: list[dict[str, Any]] = []
    used: set[int] = set()
    out = []
    authority = set(settings.class_authority)
    for p in primary:
        best, best_iou = None, settings.fusion_iou
        for i, c in enumerate(checker):
            v = _iou(np.asarray(p["xyxy"], float), np.asarray(c["xyxy"], float))
            if v >= best_iou:
                best, best_iou = i, v
        if best is None:
            status = "unconfirmed"
        else:
            used.add(best)
            c = checker[best]
            if p["class"] == c["class"]:
                status = "agree"
            elif p["class"] in authority:
                status = "box_only"   # the checker cannot name this class, so it cannot contradict it
            else:
                status = "disagree"
                notes.append({"kind": "disagree", "primary_class": p["class"], "checker_class": c["class"],
                              "checker_confidence": c["confidence"], "xyxy": p["xyxy"]})
        out.append({**p, "pass": status})
    for i, c in enumerate(checker):
        if i not in used:
            notes.append({"kind": "missed_by_primary", "primary_class": "", "checker_class": c["class"],
                          "checker_confidence": c["confidence"], "xyxy": c["xyxy"]})
    return out, notes


def run_detection_checked(video: Path, slot: str, cfg_primary: DetectionConfig, cfg_checker: DetectionConfig, settings: EnsembleSettings,
                          det_primary: Detector | None = None, det_checker: Detector | None = None, out_dir: Path | None = None,
                          live: bool = False) -> Path:
    """Primary model's boxes are the result; the checker only adds statuses and checker_notes.csv. Frame rate comes from the primary config."""
    import time

    import cv2

    from pattom.prepare import probe

    info = probe(video)
    if info.is_vfr:
        raise ValueError(f"{video} is variable frame rate; prepare it first (pattom cfr)")
    fps = info.r_frame_rate
    stride = max(1, round(fps / cfg_primary.process_fps))
    det_primary = det_primary or UltralyticsDetector(cfg_primary)
    det_checker = det_checker or UltralyticsDetector(cfg_checker)
    out_dir = out_dir or RUNS / slot / video.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "detections.csv"
    ignored = [Counter(), Counter()]
    seen: Counter = Counter()
    kinds: Counter = Counter()
    cap = cv2.VideoCapture(str(video))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    live_path = out_dir / "live_preview.jpg"
    last_live = 0.0
    frame = n_processed = n_dets = 0
    try:
        with open(out, "w", newline="", encoding="utf-8") as f, open(out_dir / "checker_notes.csv", "w", newline="", encoding="utf-8") as nf:
            w, nw = csv.writer(f), csv.writer(nf)
            w.writerow(DETECTION_FIELDS)
            nw.writerow(NOTE_FIELDS)
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                if frame % stride == 0:
                    prim = map_labels(detect_frame(image, cfg_primary, det_primary), cfg_primary, ignored[0])
                    chk = map_labels(detect_frame(image, cfg_checker, det_checker), cfg_checker, ignored[1])
                    dets, notes = check_boxes(prim, chk, settings)
                    if live and time.time() - last_live > 0.7:
                        last_live = time.time()
                        _write_live(live_path, image, dets, frame, total, fps)
                        pct = f" ({100 * frame / total:.0f}%)" if total else ""
                        print(f"detect: frame {frame}/{total}{pct}, {len(dets)} box(es), checked by a second model, {n_dets} so far", flush=True)
                    for d in dets:
                        x1, y1, x2, y2 = (round(float(v), 2) for v in d["xyxy"])
                        w.writerow([frame, round(frame / fps, 4), d["class"], d["raw_label"], round(d["confidence"], 4), x1, y1, x2, y2, d["pass"]])
                        n_dets += 1
                        seen[d["pass"]] += 1
                    for n in notes:
                        x1, y1, x2, y2 = (round(float(v), 2) for v in n["xyxy"])
                        nw.writerow([frame, round(frame / fps, 4), n["kind"], n["primary_class"], n["checker_class"], round(n["checker_confidence"], 4), x1, y1, x2, y2])
                        kinds[n["kind"]] += 1
                    n_processed += 1
                frame += 1
    finally:
        cap.release()
    RunMetadata(
        slot=slot,
        stage="C.detection",
        video_file=str(video),
        video_sha256=sha256_file(video),
        fps=fps,
        width=info.width,
        height=info.height,
        model_name=f"{det_primary.name} (checked by {det_checker.name})",
        model_version=f"{det_primary.version}+{det_checker.version}",
        confidence_threshold=cfg_primary.confidence_threshold,
        tiling_settings={"models": [tiling_settings(cfg_primary), tiling_settings(cfg_checker)]}
        if (cfg_primary.tiles or cfg_primary.slicing or cfg_checker.tiles or cfg_checker.slicing) else None,
        parameters={"process_fps": cfg_primary.process_fps, "frame_stride": stride, "imgsz": cfg_primary.imgsz, "frames_read": frame,
                    "frames_processed": n_processed, "detections": n_dets, "class_map": cfg_primary.class_map,
                    "ignored_label_counts": dict(ignored[0]),
                    "checker": {"name": det_checker.name, "class_map": cfg_checker.class_map, "ignored_label_counts": dict(ignored[1]),
                                "overlap_iou": settings.fusion_iou, "class_authority": settings.class_authority,
                                "primary_box_status": dict(seen), "notes": dict(kinds),
                                "weight_in_result": 0}},
    ).write(out_dir / "detections.run.json")
    return out
