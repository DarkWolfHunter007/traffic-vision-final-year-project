"""Stage D: tracking with ByteTrack (ARCHITECTURE section 3, FR-04).

ByteTrack (Zhang et al., ECCV 2022) associates high-confidence detections
first, then uses low-confidence ones to keep existing tracks alive through
occlusion (buses, cables). Implemented here on the detections file so the
tracker can be re-run without re-running YOLO.

A detector can put two boxes with different labels on one vehicle (UVH-26: Hatchback
and Sedan). With ``one_box_iou`` set, only the most confident of such boxes is
tracked, so the vehicle is not counted twice. UVH-26 also puts an oversized box of one
fixed size around many buses; ``inner_box_classes`` keeps the inner box when two boxes
of such a class lie one inside the other. detections.csv keeps every box.

The tracker choice is open (O7: ByteTrack or BoT-SORT). Only ByteTrack is
implemented; the run metadata records it.

Outputs, per video:
- tracks.csv: one row per tracked box (ARCHITECTURE 4.2; ground columns are
  filled later by the ground mapping, never from raw pixels).
- track_summary.csv: one row per track with its majority class and the number
  of class changes, used by the review flags (FR-06).
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from itertools import groupby
from pathlib import Path

import numpy as np
import yaml
from scipy.optimize import linear_sum_assignment

from pattom.boxes import ios_matrix, iou_matrix, nms
from pattom.kalman import KalmanXYAH, xyah_to_xyxy, xyxy_to_xyah
from pattom.runmeta import RunMetadata, sha256_file

TRACK_FIELDS = ["frame", "time_s", "track_id", "class", "confidence", "x1", "y1", "x2", "y2",
                "ground_x_m", "ground_y_m"]
SUMMARY_FIELDS = ["track_id", "first_time_s", "last_time_s", "n_boxes", "majority_class",
                  "class_changes", "classes_seen"]
SAME_SIZE_PX = 2.0  # rounding room when two boxes are compared for being exactly the same size


@dataclass
class TrackerConfig:
    """ByteTrack settings. These are tool settings, tuned on the test clip."""

    high_thresh: float
    low_thresh: float
    new_track_thresh: float
    match_iou: float  # minimum IoU to accept a first-stage match
    low_match_iou: float  # minimum IoU for the low-confidence second stage
    track_buffer_s: float  # how long a lost track is kept before it is dropped
    name: str = "bytetrack"
    one_box_iou: float | None = None  # boxes overlapping more than this are one vehicle, whatever their labels
    inner_box_classes: list[str] = field(default_factory=list)  # classes where a box around another one is dropped
    inner_box_ios: float | None = None  # how much of the inner box must lie inside the outer one
    inner_box_min_iou: float | None = None  # the inner box must also be at least this much of the outer one

    @classmethod
    def load(cls, path: Path) -> "TrackerConfig":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        cfg = cls(**data)
        if not 0 <= cfg.low_thresh < cfg.high_thresh <= 1:
            raise ValueError("need 0 <= low_thresh < high_thresh <= 1")
        if cfg.one_box_iou is not None and not 0 < cfg.one_box_iou < 1:
            raise ValueError("one_box_iou must be between 0 and 1")
        if cfg.inner_box_classes and not (cfg.inner_box_ios and cfg.inner_box_min_iou):
            raise ValueError("inner_box_classes needs inner_box_ios and inner_box_min_iou")
        if cfg.name != "bytetrack":
            raise ValueError(f"tracker {cfg.name!r} is not implemented (only bytetrack)")
        return cfg


@dataclass
class _Track:
    track_id: int
    mean: np.ndarray
    cov: np.ndarray
    last_frame: int
    confirmed: bool = False
    hits: int = 1
    classes: list[str] = field(default_factory=list)

    def box(self) -> np.ndarray:
        return xyah_to_xyxy(self.mean)


def _match(tracks: list[_Track], boxes: np.ndarray, min_iou: float):
    if not tracks or len(boxes) == 0:
        return [], list(range(len(tracks))), list(range(len(boxes)))
    iou = iou_matrix(np.array([t.box() for t in tracks]), boxes)
    rows, cols = linear_sum_assignment(-iou)
    pairs = [(r, c) for r, c in zip(rows, cols) if iou[r, c] >= min_iou]
    mr, mc = {r for r, _ in pairs}, {c for _, c in pairs}
    return pairs, [i for i in range(len(tracks)) if i not in mr], [j for j in range(len(boxes)) if j not in mc]


class ByteTracker:
    def __init__(self, cfg: TrackerConfig, fps: float):
        self.cfg = cfg
        self.kf = KalmanXYAH()
        self.max_lost_frames = max(1, round(cfg.track_buffer_s * fps))
        self.tracks: list[_Track] = []
        self._next_id = 1

    def update(self, frame: int, boxes: np.ndarray, scores: np.ndarray, classes: list[str]):
        """Advance to `frame`. Returns [(track_id, det_index)] for matched detections."""
        boxes = np.asarray(boxes, float).reshape(-1, 4)
        scores = np.asarray(scores, float)
        for t in self.tracks:
            # one predict step per elapsed processed frame keeps velocity in step with the stride
            t.mean, t.cov = self.kf.predict(t.mean, t.cov)

        high = np.flatnonzero(scores >= self.cfg.high_thresh)
        low = np.flatnonzero((scores >= self.cfg.low_thresh) & (scores < self.cfg.high_thresh))
        out: list[tuple[int, int]] = []

        def apply(t: _Track, j: int) -> None:
            t.mean, t.cov = self.kf.update(t.mean, t.cov, xyxy_to_xyah(boxes[j]))
            t.last_frame = frame
            t.hits += 1
            t.confirmed = True
            t.classes.append(classes[j])
            out.append((t.track_id, int(j)))

        # Stage 1: all live tracks against high-confidence boxes.
        pairs, un_t, un_d = _match(self.tracks, boxes[high], self.cfg.match_iou)
        for r, c in pairs:
            apply(self.tracks[r], high[c])
        # Stage 2: remaining confirmed tracks against low-confidence boxes.
        rest = [self.tracks[i] for i in un_t if self.tracks[i].confirmed]
        pairs2, _, _ = _match(rest, boxes[low], self.cfg.low_match_iou)
        for r, c in pairs2:
            apply(rest[r], low[c])
        # New tracks from unmatched high-confidence boxes.
        for c in un_d:
            j = high[c]
            if scores[j] < self.cfg.new_track_thresh:
                continue
            mean, cov = self.kf.initiate(xyxy_to_xyah(boxes[j]))
            t = _Track(self._next_id, mean, cov, frame, classes=[classes[j]])
            self._next_id += 1
            self.tracks.append(t)
            out.append((t.track_id, int(j)))
        # Drop unconfirmed tracks that missed once, and tracks lost too long.
        self.tracks = [
            t for t in self.tracks
            if (t.confirmed or t.last_frame == frame) and frame - t.last_frame <= self.max_lost_frames
        ]
        return out


def drop_outer_boxes(boxes: np.ndarray, classes: list[str], scores: np.ndarray, cfg: TrackerConfig) -> list[int]:
    """Indices to keep. A box is dropped when a smaller box of the same (listed) class lies inside it, or when it
    overlaps a more confident box of a listed class that has exactly its size (the detector's fixed-size box, twice)."""
    wh = np.stack([boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]], axis=1)
    area = wh[:, 0] * wh[:, 1]
    outer: set[int] = set()
    big = sorted((i for i, c in enumerate(classes) if c in cfg.inner_box_classes), key=lambda i: -scores[i])
    for n, i in enumerate(big):
        if i not in outer:
            outer |= {j for j in big[n + 1:] if np.abs(wh[i] - wh[j]).max() <= SAME_SIZE_PX
                      and iou_matrix(boxes[[i]], boxes[[j]])[0, 0] >= cfg.inner_box_min_iou}
    for cls in cfg.inner_box_classes:
        idx = [i for i, c in enumerate(classes) if c == cls]
        if len(idx) < 2:
            continue
        inside = (ios_matrix(boxes[idx], boxes[idx]) >= cfg.inner_box_ios) & (iou_matrix(boxes[idx], boxes[idx]) >= cfg.inner_box_min_iou)
        outer |= {i for a, i in enumerate(idx) for b, j in enumerate(idx) if inside[a, b] and area[i] > area[j]}
    return [i for i in range(len(boxes)) if i not in outer]


def _read_detections(path: Path, stride: int):
    """Yield (frame, rows) for every processed frame up to the last one with a box, also those without any.
    One frame is held at a time: an hour of video has millions of boxes, too many to keep in memory."""
    due = 0
    with open(path, newline="", encoding="utf-8") as f:
        for frame, rows in groupby(csv.DictReader(f), key=lambda r: int(r["frame"])):
            if frame < due - stride + 1:
                raise ValueError(f"{path}: frame {frame} comes after a later frame; the rows must be in frame order")
            while due < frame:
                yield due, []
                due += stride
            if frame == due:
                yield frame, list(rows)
                due += stride


def run_tracking(detections_csv: Path, cfg: TrackerConfig, out_dir: Path | None = None) -> Path:
    det_meta = json.loads(detections_csv.with_suffix(".run.json").read_text(encoding="utf-8"))
    fps = det_meta["fps"]
    stride = det_meta["parameters"]["frame_stride"]
    out_dir = out_dir or detections_csv.parent
    # The tracker steps once per processed frame, so its buffer is in processed frames.
    tracker = ByteTracker(cfg, fps / stride)
    per_track: dict[int, list[tuple[float, str]]] = defaultdict(list)
    n_rows = n_doubles = n_outer = 0
    out = out_dir / "tracks.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(TRACK_FIELDS)
        for step, (frame, rows) in enumerate(_read_detections(detections_csv, stride)):
            boxes = np.array([[float(r[k]) for k in ("x1", "y1", "x2", "y2")] for r in rows]).reshape(-1, 4)
            scores = np.array([float(r["confidence"]) for r in rows])
            if cfg.one_box_iou is not None and len(rows) > 1:
                keep = sorted(nms(boxes, scores, cfg.one_box_iou))
                n_doubles += len(rows) - len(keep)
                rows, boxes, scores = [rows[i] for i in keep], boxes[keep], scores[keep]
            if cfg.inner_box_classes and len(rows) > 1:
                keep = drop_outer_boxes(boxes, [r["class"] for r in rows], scores, cfg)
                n_outer += len(rows) - len(keep)
                rows, boxes, scores = [rows[i] for i in keep], boxes[keep], scores[keep]
            classes = [r["class"] for r in rows]
            for tid, j in tracker.update(step, boxes, scores, classes):
                r = rows[j]
                w.writerow([frame, r["time_s"], tid, r["class"], r["confidence"],
                            r["x1"], r["y1"], r["x2"], r["y2"], "", ""])
                per_track[tid].append((float(r["time_s"]), r["class"]))
                n_rows += 1
    with open(out_dir / "track_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(SUMMARY_FIELDS)
        for tid, obs in sorted(per_track.items()):
            seq = [c for _, c in obs]
            changes = sum(a != b for a, b in zip(seq, seq[1:]))
            counts = Counter(seq)
            w.writerow([tid, obs[0][0], obs[-1][0], len(obs), counts.most_common(1)[0][0], changes,
                        ";".join(sorted(counts))])
    RunMetadata(
        slot=det_meta["slot"],
        stage="D.tracking",
        video_file=det_meta["video_file"],
        video_sha256=det_meta["video_sha256"],
        fps=fps,
        width=det_meta["width"],
        height=det_meta["height"],
        model_name=det_meta["model_name"],
        model_version=det_meta["model_version"],
        tracker=cfg.name,
        confidence_threshold=det_meta["confidence_threshold"],
        tiling_settings=det_meta["tiling_settings"],
        parameters={"tracker_config": asdict(cfg), "detections_sha256": sha256_file(detections_csv),
                    "track_rows": n_rows, "tracks": len(per_track), "double_boxes_dropped": n_doubles,
                    "outer_boxes_dropped": n_outer},
    ).write(out_dir / "tracks.run.json")
    return out
