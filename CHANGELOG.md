# Changelog

All notable changes since the restart on 14 Oct 2026. Newest first. Dates are the commit dates; the
last block is the work of 25 Oct 2026 and is listed by theme because it was committed together.
The earlier code base (phases 01 to 13, 1 to 14 Oct 2026) is in git history only.

## 2026-12-31: West and the free lefts counted correctly

- **Fix, changes results a lot:** West was counted at a place where most vehicles were not tracked yet. The count line
  (`W_in`, a local setting) now stands inside the junction: 1,108 vehicles in the hour instead of 391, and a V/C of 0.89
  to 0.97 instead of 0.31 to 0.38. West is now the fullest road. Checks: 97 % of the vehicles cross between the start
  of West's green and 3 s after its red; one green counted by eye had at least 35 vehicles, the computer gives 33; only
  2 vehicles in the hour turn from West to North. The hand count still has to confirm it.
- North and East have a free left too (confirmed by the user). East's has its own lane and its own line now (115 in the
  hour). North's shares the road, so `configs/indicators.yaml` can leave a movement out of V/C with
  `exclude_movements: [free_left]`. North's V/C becomes 0.66 to 0.85; with the free left it was 0.81 to 1.06.
- All other counts (`N_in`, `S_in`, `E_in`, `S_left_in`), delays, queues and CO₂ are unchanged. New results are in
  `runs/offpeak/full_v2/`; the 23 Dec results stay in `runs/offpeak/full/`.
- The draft options and the guide form (Version 5) and team guide (Version 4) were made again with the new counts.

## 2026-12-31: guide form, team guide and hand count

- Added a two-page form for the guide (`outputs/Pattom_guide_confirmation.pdf`) and a 12-page team guide with forms to
  print (`outputs/Pattom_team_guide.pdf`). Their sources are in `outputs/guide_source/`.
- Added a longer hand count (`outputs/manual_count_v2/`): two parts per road, at 10:00 and 40:00 of the hour, 50 minutes
  in all, for three people. The matching computer counts are in `runs/offpeak/hand_check/`, away from the counters.
- **Fix, changes results slightly:** the signal reader broke tied votes at random, so light changes moved by up to 0.2 s
  from run to run. It now gives the same answer every time. Mean greens move by at most 0.03 s from the 23 Dec log.
- **Fix:** the results sheet names the 15-minute period of every row and bar, gives each row its own vehicles, warns once
  per road, and leaves out the stop-line table when all roads are counted at the junction entry.
- Added IRC 93-1985 (signal timing) and IRC 35:2015 (zebra stripes) to `sources/register.yaml`, approved by the user.
  No result changes: the code does not read these values yet. The pipeline will redo its short steps once.
- `pattom count-check` now gives a total for each road, because "within 10 %" is judged per road.
- Check of the road map: its zebra stripes are 1.005 m apart; IRC 35:2015, Table A.4 (p. 107), gives 0.5 m + 0.5 m = 1.0 m.
  Against it: 0.93 m when the far crossing is left out, and South comes out 6 % (0.57 m) short of the tape.

## 2026-12-31: fixes from a code review

Nine findings of a review of the uncommitted work. Each one that could give a wrong result or stop a run has a test.

- **Fix:** saving an area on the Calibrate page dropped `counted_line` from `definitions.yaml`, after which the mean
  delay came out 2 to 3 times too small. Settings made in the file are now kept.
- **Fix:** delay was not worked out again after a recount. The pipeline now counts before it works out delay, and a
  changed `crossings.csv` makes the delay step run again.
- **Fix:** the results sheet left a road out of the stop-line table when its `volume_lines` named an entry line (South).
- **Fix:** `pattom count-check` compared a line over every hand-counted period, not only its own.
- **Fix:** counting stopped with an error on `tracks.csv` after a reviewer had marked a track "not a vehicle". Those
  tracks are now left out and their number is in `counting.run.json`. A track in neither summary stops the count.
- **Fix:** two stopped detection runs with different settings could end up in one file.
- A stopped detection run and the saved lamp readings are no longer used after the code that made them changed. The
  next signal reading of each video therefore decodes it once more.
- Detection results made before `cut_edge_px` existed can be reused again.

## 2026-12-23: an hour of video fits in memory

- Tracking and ground mapping read their input row by row. The full hour has 7 million boxes, too many to hold at
  once. Results are byte-identical on a 2-minute piece.
- Stopped delay and queue run about four times faster, with identical results on the 10-minute trial.
- The signal reader keeps its lamp readings (`lamp_samples.json`), so rerunning it after a change in the counts does
  not decode the video again.
- **Fix, changes results:** a green already on when the video starts was taken as the start of a cycle, which made the
  mean cycle too short. The signal reader now leaves it out.
- New signal source `fixed_cycle`: when a visible head shows a constant cycle, the green of a hidden head is read by
  laying all cycles over each other. On the full hour South's lamps give 135.0 s in every cycle (largest misfit 0.14 s).
  The run stops if the cycle is not constant.
- Definitions may name a `counted_line` per approach: mean stopped delay is then per vehicle counted, not per track.
  The tracker splits a vehicle into about 2 to 3 tracks, so the mean over tracks is too small.
- Indicators may set `min_interval_s`, to leave out the last seconds of a recording.
- **Fix, changes results:** in `sp41_stage_timing` a shortest green on a quiet road lengthened the cycle without giving
  the busy roads more green, which pushed them over capacity. The other greens now keep the V/C of SP 41's own cycle
  (our addition; SP 41 has no rule for a shortest green). North's lead is timed the same in whatever order the stages are written.
- New `python -m pattom.sumo_view`: a film of the SUMO cases side by side, standing vehicles in orange. The counters of
  standing vehicles work only when the MCE-selected plan is one of the cases.
- SUMO inputs can be built for the existing case alone, before the MCE has selected a plan. New settings: `slip_left`
  (a free left with its own lane, reported apart), `step_length_s` and `min_interval_s`. With the sublane model vehicles
  now enter side by side; before, they entered in single file and a third of the demand could not get in.
- **Changes results:** new road map, fitted to the tape distances and to equal stripe spacing on the painted crossings.
  The old map put the stripes 1.02 m apart on South but 0.55 to 0.69 m on the other roads, so their widths came out too
  small. A map made without the far North crossing put its stripes 0.93 m apart (old map 0.32 m). Ledger D24, D25.

## 2026-12-22: overlapping signal plans, correct counting, SUMO made ready for Pattom

- **Fix, changes results:** a vehicle standing on a counting line was counted each time its box wobbled over it. Each
  vehicle now counts once per line. On the 10-minute trial North's arrival line had 59 crossings from 34 vehicles.
- **Fix, changes results:** a detector can put two boxes with different labels on one vehicle (UVH-26: Hatchback and
  Sedan), and both were counted. `one_box_iou` in the tracker settings keeps only the most confident one. On the
  10-minute trial, sliced UVH-26 at the North entry went from 469 to 395 vehicles. detections.csv keeps every box.
- **Fix, changes results:** UVH-26 also draws an oversized box of one fixed size around many buses, so a bus could be
  counted twice or in the wrong lane. The tracker drops it when a better box exists (`inner_box_classes`), and a line
  can use the middle of the box for long vehicles (`centre_for: [bus]`). In a 2-minute check, South buses had been
  counted as free lefts.
- **Fix:** SUMO networks now drive on the left.
- Signal plans may overlap (`pattom.stages`): Pattom runs North, then North with South, then East, then West.
  Alternatives can be written as stages; the existing plan keeps each road's own start and green.
- New line type `entry` at the mouth of the junction, movements in `configs/lines.yaml`, `volume_lines` per approach.
- Pre-SUMO scoring: HCM 2000 delay, a CO2 change from the change in delay, per-interval scoring, and an approximation
  for actuated plans. SP 41 timing works for overlapping stages.
- SUMO: right-turners give way to an opposing green, free lefts, lane-less traffic, vehicle values from the register,
  results per approach (`sumo_by_approach.csv`), turning shares worked out per counting line.
- `count-check` compares only the lines counted by hand and refuses blank counts.
- Detection carries on from where it was if the run is stopped (`detections.partial.csv`), with the same result.
- `pattom cfr --piece-s 300` converts in pieces, so a stopped conversion carries on from the last finished piece.
- Slicing option `cut_edge_px`: drops boxes cut off by a slice edge, so bikes riding close together need not be merged.
- `pattom cfr --encoder h264_nvenc` converts long recordings on the graphics card, faster and with less memory.
- Register: HCM 2000 delay (NPTEL) and Kanagaraj and Treiber 2018 vehicle values. Ledger v0.5.2, D19 to D23.

## 2026-12-10: sliced detection (SAHI)

- Optional `slicing:` block in the detection config: a region is cut into overlapping slices (SAHI's grid), each
  detected on its own, plus the full-frame pass. Boxes are merged by `nms` or `nmm` (SAHI's GREEDYNMM), with `iou`
  or `ios` matching, class-aware or not. Every setting must be written.
- Run records keep the slice grid, detector passes per frame, elapsed time and seconds per processed frame. Reusing
  a detections file now also checks the slicing settings. The two-model modes record each model's tiles and slices.
- `pattom detect-slices` draws the tiles, slices and counting lines on one frame, to place the region without a GPU.
- The editor's live preview outlines the tiles and slices.

## 2026-12-10: signal reader checked on the whole trial clip

- Traffic-read heads can count a named line (`line: E_exit`) instead of the stop line. On the trial video East's
  vehicles creep over `E_stop` during red, so its stop-line crossings ran on into West's green; `E_exit` is
  crossed only while East moves. West uses `W_exit` because `W_stop` sits at the frame edge.
- `min_green_s` drops a short burst of vehicles slipping through (a 2 s burst of 4 at 460 s on the trial).
- Whole 10-minute trial clip: East and West within 1.7 to 4.1 s of the hand log (one East change 7 s apart),
  North within 1.4 s, South's lamps four cycles of 135.0 to 135.2 s.

## 2026-12-10: signal timings read from the whole video

- New `signal_reader` box and `pattom.signal_reader`: reads every signal cycle of a whole prepared video, because
  Pattom's timing changes from cycle to cycle. Per head: lit lamps (measured, with sway tracking and per-lamp
  thresholds chosen from the video), stop-line traffic streams (estimated), or the phase order (derived).
  Writes `signal_log_auto.csv`, `signal_cycles.csv` and `signal_summary.csv` (mean, shortest, longest, spread).
- Optional input ports in the graph: Stopped delay, Volume/capacity/V/C, Results sheet and Alternatives take the
  reader's signal log when it is wired in, else their own Signal Log CSV setting.
- Commands `pattom signal-read`, `signal-check` (automatic against hand log) and `signal-find-lamps`.
- `configs/signal_reader.example.yaml` with South's lamp boxes measured on the trial video.

## 2026-10-25: editor redesign, safer runs, results sheet

### Editor pages
- **Shared look.** One colour scheme for the pipeline, Calibrate and Signal timing pages, light and dark
  mode with a toggle, visible focus outlines, and one top bar (1 Calibrate camera, 2 Signal timings, 3 Pipeline).
- **Calibrate rewritten in four plain steps** (Distances, Count lines, Queue areas, Road widths), each tagged
  saved or unsaved.
  - Ground points are now entered as **tape distances** (point A, point B, then each point's distance to A and B).
    The x and y metres are worked out from those. `calibration/ground.yaml` keeps its format and the mapping maths
    is unchanged. Points saved in the old x/y form still load.
  - "Is the map ready?" checklist (4 map points, 1 test measurement, trusted area) before Save is allowed.
  - **Use the whole picture** option for the trusted area, plus a **reliability view**: how much the metres move if
    every map point is clicked a few pixels off, shown as colours on the frame, per stop point and queue-area corner,
    with a ring on the weakest place. It is an estimate of weakness, not the real error.
  - **Edit and lock.** Saved steps open locked with an Edit button. Unsaved edits survive leaving the page (kept in
    the browser) and can be discarded. The last video and second are remembered across pages.
  - "Start over" moved under Advanced and needs RESET typed. It still saves a backup first.
- **Signal timings page:** numbered how-to, large colour buttons with the G/A/R key, unsaved marker, remove-all tucked away.
- **Pipeline page:**
  - Toolbar with clearer names and a "How to use this page" panel.
  - **Progress bar:** step N of 17, time on this step and on the whole run, a frame counter and time left for detection,
    one chip per step, and a glow on the running box.
  - **Why a step did not run:** LOCKED and SKIPPED boxes name what they wait on, with the full reason on hover and
    in the inspector.
  - **File dropdowns** list only the files that belong to the step; example files are grouped apart.
  - Fix: dragging empty canvas to move around stopped working after the help panel was redrawn.

### Pipeline and calibration code
- `cfr` step refuses to run when its output is the same file as its source, with a message that says what to set.
- `cfr` step reuses an existing copy when its run record shows it was made from this exact source at this frame rate,
  instead of re-encoding for about 40 minutes.
- New `results_report` node and `pattom.report`: a one-page results sheet (PDF) built from the run's output files,
  with a "same basis for all roads" table; shown in the editor's preview pane with a Download button. Adds `reportlab`.
- Congestion index: new `capped_ratio` normalisation (queue length over L, stopped delay over cycle), interpretation bands, queue space **L** per approach read from `indicators.yaml`, and a weight-sensitivity table.
- `calibration.sensitivity()` and `/calib/sensitivity` for the reliability view. Calibration error messages now name
  the Calibrate steps instead of "step 1C".
- Tests added for the cfr guard, the sensitivity estimate and the congestion changes (102 tests in the full suite on the
  working machine).

## 2026-10-22
- Field data guide (Markdown and PDF), rewritten in ASD-STE100 style: what to collect on site.

## 2026-10-21
- 10-minute trial run checklist with alignment tips; handoff for finishing the trial run with another agent.

## 2026-10-20
- **Editor, review and SUMO nodes.** Problems, alternatives, pre-SUMO scoring, MCE, SUMO runs and comparison as
  editor nodes; Open in SUMO button; comparison preview shows both signal plans and the simulated change.
- Review node flags low-confidence, class-changing, vanished, short and random tracks with cropped pictures.
- Live view while detection runs; run log shows inputs, settings, gate, cache decision, outputs and a final checklist.
- UVH-26 detector config (Indian traffic cameras, auto-rickshaw class).
- **Calibrate page** first version: ground points, counting lines, approach areas, road widths, single points across the junction.
- Gate checks (O3, O4, O6), Edit Config modal, `/config` and `/gate_check`, background worker; single-instance editor.
- Signal timing logger page and `pattom count-check` (manual versus automatic counts).
- Decisions O3, O4, O6 recorded (D16 to D18), guide pending. Beta audit fixes and status.
- Several fixes: previews after restart, overlay alignment, quiet dropped connections, failed nodes show the real error.

## 2026-10-19
- Node-graph pipeline over the pattom stages, with CLI (`pattom graph`) and the first visual editor; first_run starter graph.

## 2026-10-15
- Signal phases, stopped delay, queue, V/C indicator table, CO2 estimate and congestion index.

## 2026-10-14
- Restart from the PRD and architecture documents (`docs/project/`).
- Detection (stage C) and ByteTrack tracking (stage D).
- Ground mapping, drift check and counting lines.
