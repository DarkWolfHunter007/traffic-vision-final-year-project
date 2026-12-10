"""Corrections to flagged tracks (review screen) and the YOLO training set made from them.

A correction is a human decision about one track of one video:
- set_class:   the track is really this class (car, truck, bus, two_wheeler, auto_rickshaw);
- not_vehicle: the track is not a vehicle (a false detection);
- confirmed:   the track and its class are right.

Nothing here edits detections.csv, tracks.csv or track_summary.csv. Corrections live in
labels/track_corrections.csv (one current row per video and track) with every change also
appended to labels/track_corrections_log.csv. The ground mapping step applies them when it
runs: it writes track_summary_corrected.csv (which counting and delay read when present),
leaves not_vehicle tracks out of tracks_ground.csv, and records what it did in
corrections_applied.csv and its run record.

export_yolo() writes a YOLO-format training set from the corrected frames. The label files
hold every tracked box in each exported frame with the corrections applied. Only boxes a person
reviewed are marked as such in manifest.csv: the others are the detector's own output.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

import cv2

from pattom.paths import REPO_ROOT

CLASSES = ("two_wheeler", "auto_rickshaw", "car", "bus", "truck")  # order = YOLO class ids
ACTIONS = ("set_class", "not_vehicle", "confirmed")
FIELDS = ["video", "track_id", "action", "new_class", "original_class", "flag_id", "saved_at", "note", "tracks_sha256"]
DEFAULT_FILE = REPO_ROOT / "labels" / "track_corrections.csv"
EXPORT_DIR = REPO_ROOT / "labels" / "yolo_corrections"


class CorrectionError(ValueError):
    """Bad input; the message is shown to the user."""


def _read(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)


def _log(path: Path, row: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.is_file()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def tracks_hash(run_dir: Path) -> str:
    """Track ids belong to one tracking run: a decision is only valid for the tracks.csv it was made on."""
    from pattom.runmeta import sha256_file

    p = run_dir / "tracks.csv"
    return sha256_file(p) if p.is_file() else ""


def load(video: str, file: Path | None = None, tracks_sha: str | None = None) -> dict[int, dict[str, str]]:
    """Current corrections for one video (the run folder name), by track id. With tracks_sha, only those made on
    that exact tracks.csv (after detection or tracking is rerun the track ids mean something else)."""
    return {int(r["track_id"]): r for r in _read(file or DEFAULT_FILE)
            if r["video"] == video and (tracks_sha is None or r.get("tracks_sha256", "") == tracks_sha)}


def _summary_class(run_dir: Path, track_id: int) -> str:
    for r in _read(run_dir / "track_summary.csv"):
        if int(r["track_id"]) == track_id:
            return r["majority_class"]
    raise CorrectionError(f"Track {track_id} is not in this run's track_summary.csv.")


def save(run_dir: Path, track_id: int, action: str, new_class: str = "", flag_id: str = "", note: str = "",
         file: Path | None = None) -> dict[str, str]:
    """Record one decision (replacing an earlier one for the same track) and log it."""
    file = file or DEFAULT_FILE
    if action not in ACTIONS + ("undo",):
        raise CorrectionError(f"action must be one of {ACTIONS + ('undo',)}")
    if action == "set_class" and new_class not in CLASSES:
        raise CorrectionError(f"class must be one of {CLASSES}")
    video = run_dir.name
    original = _summary_class(run_dir, track_id)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    row = {"video": video, "track_id": str(track_id), "action": action, "new_class": new_class if action == "set_class" else "",
           "original_class": original, "flag_id": str(flag_id), "saved_at": stamp, "note": note,
           "tracks_sha256": tracks_hash(run_dir)}
    rows = [r for r in _read(file) if not (r["video"] == video and int(r["track_id"]) == track_id)]
    if action != "undo":
        rows.append(row)
    rows.sort(key=lambda r: (r["video"], int(r["track_id"])))
    _write(file, rows)
    _log(file.with_name(file.stem + "_log.csv"), row)
    return row


def apply_to_run(tracks_csv: Path, file: Path | None = None) -> dict[str, int]:
    """Called by the ground mapping step. Returns counts; writes the corrected summary and the applied log.
    Removes stale outputs when this video has no corrections, so an old decision never lingers."""
    run_dir = tracks_csv.parent
    corrected, applied = run_dir / "track_summary_corrected.csv", run_dir / "corrections_applied.csv"
    sha = tracks_hash(run_dir)
    mine = load(run_dir.name, file, sha)
    stale = len(load(run_dir.name, file)) - len(mine)
    if not mine:
        for p in (corrected, applied):
            p.unlink(missing_ok=True)
        return {"reclassified": 0, "removed": 0, "confirmed": 0, "not_applied_other_tracking_run": stale}
    summary = _read(run_dir / "track_summary.csv")
    out, log, n = [], [], {"reclassified": 0, "removed": 0, "confirmed": 0, "not_applied_other_tracking_run": stale}
    for r in summary:
        tid = int(r["track_id"])
        c = mine.get(tid)
        if c and c["action"] == "not_vehicle":
            n["removed"] += 1
            log.append({"track_id": tid, "action": "not_vehicle", "from_class": r["majority_class"], "to_class": ""})
            continue
        if c and c["action"] == "set_class":
            log.append({"track_id": tid, "action": "set_class", "from_class": r["majority_class"], "to_class": c["new_class"]})
            r = {**r, "majority_class": c["new_class"]}
            n["reclassified"] += 1
        elif c:
            n["confirmed"] += 1
            log.append({"track_id": tid, "action": "confirmed", "from_class": r["majority_class"], "to_class": r["majority_class"]})
        out.append(r)
    for path, fields, rows in ((corrected, list(summary[0].keys()) if summary else [], out),
                               (applied, ["track_id", "action", "from_class", "to_class"], log)):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    return n


def removed_tracks(run_dir: Path, file: Path | None = None) -> set[int]:
    return {t for t, c in load(run_dir.name, file, tracks_hash(run_dir)).items() if c["action"] == "not_vehicle"}


def summary_path(folder: Path) -> Path:
    """The class table counting and delay should read: the corrected one when corrections were applied."""
    p = folder / "track_summary_corrected.csv"
    return p if p.is_file() else folder / "track_summary.csv"


# ---------------------------------------------------------------------------- YOLO export


def export_yolo(run_dir: Path, video_path: Path, out_dir: Path | None = None, file: Path | None = None) -> dict[str, int | str]:
    """Full-frame images and YOLO label files for the frames of reviewed tracks. Does not train anything."""
    out_dir = out_dir or EXPORT_DIR
    mine = load(run_dir.name, file, tracks_hash(run_dir))
    if not mine:
        raise CorrectionError("No corrections saved for this video's current tracking run yet.")
    flags = {int(f["track_id"]): f for f in _read(run_dir / "review" / "review_flags.csv")}
    frames: dict[int, set[int]] = {}
    for tid in mine:
        fl = flags.get(tid)
        if fl:
            frames.setdefault(int(fl["frame"]), set()).add(tid)
    if not frames:
        raise CorrectionError("The corrected tracks have no flagged frame in review_flags.csv.")
    tracks = _read(run_dir / "tracks.csv")
    by_frame: dict[int, list[dict[str, str]]] = {}
    for r in tracks:
        fr = int(r["frame"])
        if fr in frames:
            by_frame.setdefault(fr, []).append(r)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise CorrectionError(f"Cannot open the video {video_path.name}.")
    images, labels = out_dir / "images", out_dir / "labels"
    images.mkdir(parents=True, exist_ok=True)
    labels.mkdir(parents=True, exist_ok=True)
    manifest = _read(out_dir / "manifest.csv")
    manifest = [m for m in manifest if m["video"] != run_dir.name]
    n_img = n_box = n_rev = 0
    try:
        for fr in sorted(frames):
            cap.set(cv2.CAP_PROP_POS_FRAMES, fr)
            ok, img = cap.read()
            if not ok:
                continue
            h, w = img.shape[:2]
            stem = f"{run_dir.name}_f{fr:06d}"
            lines = []
            for r in by_frame.get(fr, []):
                tid = int(r["track_id"])
                c = mine.get(tid)
                if c and c["action"] == "not_vehicle":
                    continue
                cls = c["new_class"] if c and c["action"] == "set_class" else (r["class"] if not c else c["original_class"])
                if cls not in CLASSES:
                    continue
                x1, y1, x2, y2 = (float(r[k]) for k in ("x1", "y1", "x2", "y2"))
                x1, x2, y1, y2 = max(0.0, x1), min(float(w), x2), max(0.0, y1), min(float(h), y2)
                if x2 <= x1 or y2 <= y1:
                    continue
                lines.append(f"{CLASSES.index(cls)} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}")
                manifest.append({"video": run_dir.name, "image": f"images/{stem}.jpg", "frame": str(fr), "track_id": str(tid), "class": cls,
                                 "reviewed": "yes" if c else "no", "action": c["action"] if c else ""})
                n_box += 1
                n_rev += bool(c)
            cv2.imwrite(str(images / f"{stem}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
            (labels / f"{stem}.txt").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            n_img += 1
    finally:
        cap.release()
    with open(out_dir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["video", "image", "frame", "track_id", "class", "reviewed", "action"])
        w.writeheader()
        w.writerows(manifest)
    names = "\n".join(f"  {i}: {c}" for i, c in enumerate(CLASSES))
    (out_dir / "data.yaml").write_text(
        "# YOLO training set made from review corrections (pattom). Not trained yet.\n"
        "# Split train and validation by time block (ARCHITECTURE), never by random frames of one clip.\n"
        "# Boxes marked reviewed: no in manifest.csv are the detector's own output, not checked by a person.\n"
        f"path: {out_dir.as_posix()}\ntrain: images\nval: images\nnames:\n{names}\n", encoding="utf-8")
    return {"images": n_img, "boxes": n_box, "reviewed_boxes": n_rev, "folder": out_dir.relative_to(REPO_ROOT).as_posix()
            if REPO_ROOT in out_dir.parents else str(out_dir)}
