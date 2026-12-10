# Pattom signal-timing study

Final-year Civil Engineering project, Group 4: *Optimization of Traffic Management Strategies for Vehicular Emission
Reduction at Urban Intersections*, Pattom intersection, Thiruvananthapuram.

The study asks whether re-optimised or dynamic signal timing at Pattom can reduce delay, stops and estimated emissions.
From one fixed-camera video the pipeline produces counts, signal timing, queue, stopped delay, V/C, a congestion index and an
idle CO2 estimate per approach, then compares the existing signal plan with one selected alternative in SUMO.

```text
raw video -> preparation (CFR, lens correction) -> YOLO detection -> tracking -> review
  -> ground map (pixels to metres) -> counts, signal phases, queue, stopped delay, V/C
  -> congestion index + emission estimate -> problems -> alternatives -> MCE -> SUMO -> comparison
  -> results sheet (PDF)
```

Where the project stands, the timeline and what is left are in [`docs/PROGRESS.md`](docs/PROGRESS.md).
What changed and when is in [`CHANGELOG.md`](CHANGELOG.md).

## Rules the code follows

- No invented numbers. Constants (saturation flow, PCU, emission factors) come only from `sources/register.yaml`. A missing value raises `SourceGap`.
- Open decisions are never defaulted. The step stops ("LOCKED") until the value is filled in the config and approved.
- Originals in `data/raw/` and `raw-video/` are never written to. Every output has a `.run.json` with source SHA-256, settings and code revision.
- Metres are never read from raw pixels, only through a ground map that has a check error.
- YOLO only detects. It does not calculate volume, delay, V/C, index or emissions.

Details: `docs/project/AI_RULES.md`.

## Quick start

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and `ffmpeg` on PATH.

```text
uv sync --python 3.12 --group dev --extra detect
uv run pytest
uv run pattom editor
```

The editor opens at `http://127.0.0.1:8765/`. It runs only on your own PC.

**GPU on Windows.** PyPI's PyTorch for Windows is CPU-only. For an NVIDIA GPU replace it inside `.venv`, then run commands with `--no-sync`:

```text
uv pip install --reinstall torch torchvision --index-url https://download.pytorch.org/whl/cu126
uv run --no-sync python -c "import torch; print(torch.cuda.is_available())"
```

Weights are never downloaded by the code. Put the `.pt` file in `models/` and name it in the detection config.

## Using the editor

The top bar has three pages, in the order to use them.

1. **Calibrate camera** (four steps, each tagged saved or unsaved):
   - *Distances:* click points on the road and type the tape distances. Point A is the start, B a second spot, and each other point needs its distance to A and to B. Add one test measurement that was not used for the map, then outline the trusted area (or use the whole picture). A checklist tells you when the map is ready; the reliability view colours the frame to show where the metres are weakest.
   - *Count lines:* draw each counting line, say what it counts (arrival, stop line, exit) and check the direction arrow.
   - *Queue areas:* outline the queue area and click the stop point for each road, and give its signal head.
   - *Road widths:* measure each road width on the picture or type a tape width.
   - Saved steps are locked until you press **Edit**. Unsaved edits are kept in the browser if you leave the page.
2. **Signal timings:** play the video and press **G**, **A** or **R** the moment a signal head changes; **1 to 4** picks the head. Log at least two greens per head so a full cycle can be measured. Save writes `configs/signal_log.csv`. Pattom's timing changes from cycle to cycle, so for a whole recording use the **Signal timings from the video** box instead (below) and keep a short hand log only to check it.
3. **Pipeline:** the node graph. **Run** runs every step in order; **Run up to selected** stops at the box you picked. A progress bar shows the step and time. Badges: CACHED (reused an earlier result), LOCKED (waiting for a decision or approval), SKIPPED (an earlier step did not finish). Hover a box or select it to see the exact reason. Each box's file dropdown lists only files for that step. The **Results sheet (PDF)** box makes a one-page report you can view in the editor and download.

The pipeline can also be run from the command line:

```text
uv run pattom graph configs/graphs/pattom.example.yaml --validate-only
uv run pattom graph my_pipeline.yaml
```

## Signal timings from the video

Pattom's signals may change their cycle and greens over the day, so one hand-logged cycle cannot stand for an
hour. The **Signal timings from the video** box (`signal_reader`, `pattom.signal_reader`) reads every cycle of a
whole prepared video. Each signal head is read one of three ways, set in `configs/signal_reader.yaml` (copy
`configs/signal_reader.example.yaml`):

| Way | When | Value type | On the trial video (10 min) |
|---|---|---|---|
| `lamps` | the head faces the camera; its lit lamps are read from the pixels, following the camera's sway | measured | South: within 0.4 s of the hand log at three changes; it also showed one hand-logged change 3 s late |
| `traffic` | the head cannot be seen; a stream of vehicles crossing a counting line marks the green (green includes amber) | estimated | East and West (from `E_exit`, `W_exit`): 1.7 to 4.1 s from the hand log, one East change 7 s apart |
| `sequence` | neither works; the green starts when one head's green ends and stops with another's | derived | North: 0.7 and 1.4 s from the hand log |

On the trial video (minutes 10 to 20 of `FULL-Video.mov`) South's lamps gave four cycles of 135.0 to 135.2 s, with
greens of 38.8 to 39.0 s and ambers of 3.8 to 4.2 s. Whether the plan changes over the hour is for the full run to show.

Wire it after **Counting** (it uses `crossings.csv`) and connect its `signal_log` output to the optional
`signal_log` input of Stopped delay, Volume/capacity/V/C, Results sheet and Alternatives; their own Signal Log CSV
setting is then not used. It writes `signal_log_auto.csv`, `signal_cycles.csv` (one row per head and cycle) and
`signal_summary.csv` (mean, shortest, longest and spread of cycle, green and amber per head) in the run folder.

A traffic-read head counts its approach's stop line unless `line:` names another counting line. Use a line just
inside the junction where vehicles creep over the stop line during red: on the trial video East's stop-line
crossings ran on 20 s into West's green, while `E_exit` was crossed only while East moved. `min_green_s` drops a
few vehicles slipping through. Once movements are assigned in `configs/lines.yaml`, `movements:` keeps only the
movements that obey the head.

```text
uv run pattom signal-read data/cfr/clip.mp4 runs/test/clip
uv run pattom signal-check runs/test/clip/signal_log_auto.csv configs/signal_log.csv
uv run pattom signal-find-lamps data/cfr/clip.mp4 configs/signal_log.csv --seconds 300
```

`signal-check` matches every hand-logged change to the nearest automatic one. `signal-find-lamps` suggests lamp
boxes for a new recording from a few hand-logged changes; check them on the picture before using them.

## Sliced detection (SAHI)

Far vehicles on the North and East arms are small in a 4K frame that the detector shrinks to 1280 px. With a
`slicing:` block in the detection config, the detect step also cuts a region into overlapping slices and detects
each slice at full size, as in SAHI (Akyon, Altinuc and Temizel, ICIP 2022). The full-frame pass still runs, and
all boxes are merged before tracking: `merge: nmm` with `match_metric: ios` joins a vehicle cut by a slice edge into
one box. Every setting must be written; none has a default. See the commented block in
`configs/detection.example.yaml`.

Each slice adds one detector pass per processed frame, and the run record shows `detector_passes_per_frame`,
`elapsed_s` and `s_per_processed_frame`, so the cost of the long video can be worked out from the 10-minute clip.
Check where the slices fall before a run (no GPU needed):

```text
uv run pattom detect-slices data/cfr/clip.mp4 --config configs/detection_sahi.yaml --at 60
```

## Configs and gates

Active configs are copied from the `*.example.yaml` files and tuned per site; they are not committed.
A value marked `null` in an example is an open decision. The matching step stays LOCKED until it is filled.

| Gate | File | Needs |
|---|---|---|
| O6 | `configs/definitions.yaml` | stopped speed, speed window, maximum gap, approach zones with stop points in metres |
| O3 | `configs/indicators.yaml` | PCU table (`table_3_1` or `table_III_1`), approach widths, signal head and queue space L per approach |
| O4 | `configs/congestion.yaml` | indicators, weights (sum 1) and bands |
| H, I, O13 | `configs/decision.yaml` | problem rules, head-to-phase groups, alternatives, scoring and MCE weights |
| SUMO | `configs/sumo.yaml` | junction centre, approach ends and lanes, vehicle types, seeds, emission method |

The signal log (`configs/signal_log.csv`) must hold a full cycle (two greens) for every signal head used.

## What is built

| Stage | Module | Status |
|---|---|---|
| Source register, labelled values, run metadata | `pattom.register`, `pattom.values`, `pattom.runmeta` | Done |
| B Preparation | `pattom.prepare` | Done: VFR probe, constant-frame-rate copy (reuses a verified copy), lens calibration, undistortion |
| C Detection | `pattom.detection` | Done: YOLO, optional far-arm tiles or SAHI slicing, explicit label mapping; UVH-26 config for auto-rickshaws |
| D Tracking | `pattom.tracking` | Done: ByteTrack |
| E Review | `pattom.review` | Done: flags doubtful tracks with pictures |
| F Ground map, drift | `pattom.ground` | Done: homography, check error in metres, drift check |
| F Counting | `pattom.counting` | Done: arrival, stop and exit lines, movements |
| F Capacity and V/C | `pattom.capacity` | Done: IRC SP 41 section 7.6, PCU table must be named |
| F Signal phases | `pattom.signals` | Done: cycles and green, amber, red from the log |
| F Signal timings from the video | `pattom.signal_reader` | Done: lamps, traffic or phase order per head; per-cycle table with mean, shortest, longest |
| F Stopped delay, queue | `pattom.delay` | Done: needs the O6 definitions |
| F Indicator table | `pattom.indicators` | Done |
| G Emissions (idle CO2) | `pattom.emissions` | Done for idle CO2 from registered factors; moving-vehicle CO2 waits for a source |
| G Congestion index | `pattom.congestion` | Done: versioned formula, bands, weight-sensitivity table |
| H to M Problems, alternatives, pre-SUMO, MCE, SUMO, comparison | `pattom.graph.nodes` | Built as editor steps; need the decision and SUMO configs |
| Results sheet | `pattom.report` | Done: one-page PDF from a run's files |

The status of the real data, the decisions taken and what remains is in [`docs/PROGRESS.md`](docs/PROGRESS.md).

## Command-line steps

```text
uv run pattom probe data/raw/IMG_1483.MOV
uv run pattom cfr raw-video/clip.mov data/cfr/clip.mp4 --slot test
uv run pattom detect data/cfr/clip.mp4 --slot test
uv run pattom track runs/test/clip/detections.csv
uv run pattom ground --tracks runs/test/clip/tracks.csv
uv run pattom count runs/test/clip/tracks.csv --interval-s 900
uv run pattom signals configs/signal_log.csv
uv run pattom delay runs/test/clip/tracks.csv --signal-log configs/signal_log.csv
uv run pattom indicators runs/test/clip --signal-log configs/signal_log.csv
uv run pattom congestion runs/test/clip/approach_indicators.csv
uv run pattom emissions runs/test/clip/vehicle_delay.csv
```

Outputs are in `runs/<slot>/<video>/` with a `.run.json` beside each. The lens calibration commands are `pattom calibrate-lens` and `pattom undistort`.

## Folder layout

`data/` (raw, cfr, undistorted; not in git), `raw-video/` (originals, not in git), `sources/` (register), `calibration/`,
`configs/`, `labels/`, `models/`, `runs/<slot>/`, `outputs/`, `sumo/`, `docs/`, `src/pattom/`, `tests/`.
`docs/project/` holds the PRD, architecture, plan, AI rules, task ledger, and the IRC SP 41 and emission source extracts.
`docs/guides/` has the field data guide, the trial run checklist and the SUMO setup guide.
