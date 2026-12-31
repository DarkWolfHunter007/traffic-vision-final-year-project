"""Reuse a result that is already on disk when its run record matches the settings now.

Detection is the 20-minute step. If its saved cache entry is gone (another run on another video replaces it) but
runs/<slot>/<video>/detections.csv is there and its run record shows it was made from this exact video, with this
exact model file and these exact settings, and the file is complete, the step takes it instead of detecting again.
Anything that does not match, or any doubt, means the step runs as usual.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from pattom.detection import DetectionConfig, tiling_settings
from pattom.paths import REPO_ROOT, RUNS
from pattom.runmeta import sha256_file


def _path(value) -> Path:
    p = Path(str(value))
    return p if p.is_absolute() else REPO_ROOT / p


def _used(settings: dict | None) -> dict | None:
    """Settings without those left unset: a run made before a setting existed has no such key, which means the same."""
    return None if settings is None else {k: v for k, v in settings.items() if v is not None}


def adopt_detections(inputs: dict, params: dict, sha: Callable[[Path], str] = sha256_file) -> tuple[dict[str, str] | None, str]:
    """(outputs, note) when the existing detections.csv can be reused, else (None, why not). Only the one-model modes."""
    mode = params.get("mode") or "one_model"
    if mode not in ("one_model", "second_only"):
        return None, ""
    video = _path(inputs.get("video") or "")
    csv_path = RUNS / str(params.get("slot") or "test") / video.stem / "detections.csv"
    meta_path = csv_path.with_name("detections.run.json")
    if not (video.is_file() and csv_path.is_file() and meta_path.is_file()):
        return None, ""
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        cfg = DetectionConfig.load(_path(params["config2"] if mode == "second_only" else params["config"]))
        weights = cfg.weights_path()
        prm = meta.get("parameters", {})
        checks = [
            (meta.get("stage") == "C.detection", "the run record is not a detection record"),
            (meta.get("video_sha256") == sha(video), "it was made from a different video"),
            (meta.get("model_name") == weights.name and meta.get("model_version") == sha256_file(weights)[:16], "it used a different model file"),
            (abs(float(meta.get("confidence_threshold") or -1) - cfg.confidence_threshold) < 1e-9, "the confidence threshold differs"),
            (prm.get("process_fps") == cfg.process_fps, "the processing frame rate differs"),
            (prm.get("imgsz") == cfg.imgsz, "the image size differs"),
            (prm.get("half") == cfg.half, "the half-precision setting differs"),
            (prm.get("class_map") == cfg.class_map, "the class mapping differs"),
            ((meta.get("tiling_settings") or {}).get("tiles", []) == (cfg.tiles or []), "the tile settings differ"),
            (_used((meta.get("tiling_settings") or {}).get("slicing")) == _used((tiling_settings(cfg) or {}).get("slicing")),
             "the slicing settings differ"),
        ]
        for ok, why in checks:
            if not ok:
                return None, f"found {csv_path.relative_to(REPO_ROOT).as_posix()}, but {why}"
        with open(csv_path, "rb") as f:
            rows = sum(1 for _ in f) - 1
        if rows != prm.get("detections"):
            return None, f"found {csv_path.name}, but it is incomplete ({rows} rows, its record says {prm.get('detections')})"
    except (OSError, ValueError, KeyError, FileNotFoundError, TypeError) as e:
        return None, f"found an existing detections file but could not check it ({type(e).__name__})"
    note = (f"{csv_path.relative_to(REPO_ROOT).as_posix()} was made from this exact video with {weights.name} and these settings "
            f"({prm.get('detections'):,} boxes), so detection is not repeated")
    return {"detections": str(csv_path)}, note
