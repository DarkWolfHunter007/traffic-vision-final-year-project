"""Box helpers (pixel xyxy)."""

from __future__ import annotations

import numpy as np


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    a, b = np.asarray(a, float), np.asarray(b, float)
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a[:, None] + area_b[None, :] - inter, 1e-9)


def nms(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float) -> list[int]:
    """Greedy class-agnostic non-maximum suppression; returns kept indices."""
    order = list(np.argsort(-np.asarray(scores)))
    keep: list[int] = []
    while order:
        i = order.pop(0)
        keep.append(int(i))
        if not order:
            break
        ious = iou_matrix(boxes[[i]], boxes[order])[0]
        order = [j for j, v in zip(order, ious) if v <= iou_thresh]
    return keep


def ios_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Intersection over the smaller of the two boxes (1.0 when one box lies inside the other)."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    a, b = np.asarray(a, float), np.asarray(b, float)
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(np.minimum(area_a[:, None], area_b[None, :]), 1e-9)


MATCH_METRICS = {"iou": iou_matrix, "ios": ios_matrix}


def greedy_merge(boxes: np.ndarray, scores: np.ndarray, labels: list[str], mode: str, metric: str,
                 threshold: float, class_aware: bool) -> list[tuple[int, np.ndarray]]:
    """Merge overlapping boxes, highest score first; returns (kept index, box) pairs.

    A box matches a kept box when their overlap (``metric``: iou, or ios = intersection over the smaller box)
    is above ``threshold`` and, with ``class_aware``, it has the same label. ``mode`` "nms" drops the matches;
    "nmm" (non-maximum merging, as in SAHI's GREEDYNMM) widens the kept box to cover them, so a vehicle cut
    by a slice edge joins the whole box of the same vehicle. The kept box keeps its own score and label.
    """
    if mode not in ("nms", "nmm"):
        raise ValueError(f"merge must be nms or nmm, got {mode!r}")
    if metric not in MATCH_METRICS:
        raise ValueError(f"match_metric must be one of {sorted(MATCH_METRICS)}, got {metric!r}")
    boxes = np.asarray(boxes, float)
    order = list(np.argsort(-np.asarray(scores), kind="stable"))
    out: list[tuple[int, np.ndarray]] = []
    while order:
        i = int(order.pop(0))
        box = boxes[i].copy()
        if order:
            overlap = MATCH_METRICS[metric](boxes[[i]], boxes[order])[0]
            matched = [j for j, v in zip(order, overlap)
                       if v > threshold and (not class_aware or labels[j] == labels[i])]
            if matched:
                if mode == "nmm":
                    group = boxes[[i, *matched]]
                    box = np.array([group[:, 0].min(), group[:, 1].min(), group[:, 2].max(), group[:, 3].max()])
                gone = set(matched)
                order = [j for j in order if j not in gone]
        out.append((i, box))
    return out
