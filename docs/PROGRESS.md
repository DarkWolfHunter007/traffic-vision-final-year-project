# Project progress, from the start

Group 4, Final-year Civil Engineering project: *Optimization of Traffic Management Strategies for Vehicular
Emission Reduction at Urban Intersections*, Pattom intersection, Thiruvananthapuram. Owner: Allen MT Maliyil.
Guide: Dr. Reshmy D. S.

This is the full story of the project so far, written for the report. It says what was done, when, what the
numbers are, which decisions the guide has not confirmed, and what is left. It is built from the git history,
`docs/project/tasks.json` and the files of the latest run. Status checked on 25 Oct 2026.

## 1. Where we started

| Date | What happened |
|---|---|
| 1 Oct 2026 | Repository created. A general "Traffic Vision" application was specified as a master prompt and 13 phase prompts (video input, detection, tracking, trajectories, counting, speed, queues, review, active learning, evaluation, dashboard). |
| 11 to 14 Oct | Those 13 phases were implemented as a generic traffic-analysis application, with audits and fixes. |
| 14 Oct | **Restart.** The study question became specific: can a signal-timing and phasing change at Pattom reduce delay, stops and estimated emissions? The code was rebuilt from new documents (PRD, Architecture, Plan, AI rules, task ledger) so that every number traces to a source or to the footage. The earlier code stays in git history only. |

## 2. What the study does

The pipeline, in the order it runs:

1. **Prepare** the video: constant frame rate, lens correction if needed.
2. **Detect** vehicles (YOLO) and **track** them (ByteTrack). The detector only finds vehicles; it calculates nothing else.
3. **Review** doubtful tracks.
4. **Map pixels to metres** with ground points measured on site; every metre value carries a check error.
5. **Count** vehicles on lines per approach and movement; read the **signal timing** from the footage.
6. **Traffic parameters:** volume in PCU/h, capacity and V/C (IRC SP 41), stopped delay, queue length.
7. **Congestion index** and **idle CO2 estimate.**
8. **Problems, alternatives, scoring (MCE),** then **SUMO** to compare the existing plan with the single selected plan.

Rules that shape all of it (`docs/project/AI_RULES.md`): no invented numbers; constants come only from
`sources/register.yaml`; open decisions stay open in code and stop the run until filled; originals are never written to;
metres are never computed from raw pixels; SUMO output never feeds the MCE.

## 3. Timeline since the restart

| Date | Milestone |
|---|---|
| 14 Oct | Documents written. Detection, tracking, ground mapping, drift check and counting lines built. |
| 15 Oct | Signal phases, stopped delay, queue, V/C table, CO2 estimate and congestion index built. |
| 19 Oct | Whole pipeline turned into a **node graph** with a command line and a visual editor. Decisions O3, O4, O6 taken by the author (guide pending). |
| 20 Oct | Editor grew nodes for problems, alternatives, pre-SUMO scoring, MCE, SUMO and comparison; review node; live detection view; first **Calibrate** page; signal timing logger; gate checks; UVH-26 detector config; beta audit and fixes. |
| 21 to 22 Oct | 10-minute trial recording prepared; trial checklist and field data guide written. |
| 25 Oct | 10-minute trial run through counting, delay, queue, V/C, emissions and the congestion index. Editor interface redesigned (see section 6). Results sheet (PDF) added. |

## 4. Decisions taken, and what the guide has not confirmed

Decided by the author, **guide confirmation pending** (kept visible in the ledger as `guide_confirmed: false`):

- **O3 / D16:** capacity method IRC SP 41 section 7.6; PCU table = SP 41 Table 3.1. For the five project classes both SP 41 tables give the same values.
- **O4 / D17:** congestion index = mean of three parts, each capped at 1: V/C, queue length ÷ queue space L, stopped delay ÷ cycle. Equal weights (1/3). Read as a relative ranking, with a weight-sensitivity table. The weights are not evidence-based and the report must say so.
- **O6 / D18:** speed window 2 s, maximum gap 1 s; queue = stopped vehicles inside the approach zone, length to the last one, taken once per cycle at its longest. **The stopped-speed threshold is still open:** it is meant to be read from calibrated footage. The run used 5 km/h as a **test value only**.

Still open in the ledger: O7 (final YOLO version and class list), O9 (free-left movements), O10 (handling of the west approach), O11 (deadlines), O12, O13 (MCE weights and scoring), O14 (SUMO calibration tolerance), O15, O16, O17, O18. The ledger statuses have not been updated to match the code since 14 Oct; only three tasks are marked DONE there.

## 5. Results so far (10-minute trial, slot "test", video `trial_10minV2.mp4`)

Every value below is read from the run files in `runs/test/trial_10minV2/` and is **derived** from counts and measurements
with draft definitions. It is a pipeline test, not a final result.

| Approach | Volume PCU/h | Capacity PCU/h | V/C | Mean stopped delay (s) | Max queue (m) | Index |
|---|---|---|---|---|---|---|
| North | 402.0 | 1504.6 | 0.267 | 9.6 | 16.0 | 0.22 light |
| South | 968.9 | 1552.9 | 0.624 | 13.1 | 30.7 | 0.49 moderate |
| East | 168.0 | 1295.3 | 0.130 | 12.3 | 17.0 | 0.10 light |
| West | no arrival-line count, so no volume, no V/C, no index | | | | | |

Read these with the following limits:

- **Signal log:** one complete cycle per head, so green and cycle times rest on a single measurement; North, East and West have no amber logged.
- **Queue space L:** 51.2 m (north), 40.5 m (south), 209.3 m (east), 90.3 m (west), measured on a map and still provisional; the index depends strongly on L.
- **Detector:** the general `yolo11m.pt` was used. It has no auto-rickshaw class, so autos are counted as car, two-wheeler or truck. The UVH-26 model, which has a three-wheeler class, is in `models/` and has only been run on the short test clip.
- **Ground map:** four approaches have stop points in metres, but the map was built from five points close together near the middle of the junction. The reliability view estimates about ±0.1 m at the south stop point and about ±2 m at north. North and west are weak until more tape points are measured near them.
- **Formula status:** the formula is the authors' proposal and waits for the guide.
- **"Same basis for all roads":** the results sheet also lists all four roads on stop-line counts (so West gets a value), derived from the same counts with the same code.

## 6. Interface work (25 Oct)

The editor is the main working tool, so it was redesigned for someone who is not a programmer:

- Four-step **Calibrate** page with **tape-distance entry** (no x/y metres to work out), a readiness checklist, a **reliability view** of the ground map, edit/lock and kept drafts.
- **Signal timing** page with a how-to and large colour buttons.
- **Pipeline** page with a progress bar, plain reasons for locked or skipped steps, file dropdowns limited to the right files, and a safer first step that refuses to overwrite its own source.
- **Results sheet (PDF)** step with an in-editor viewer and a download button.

The full list is in `CHANGELOG.md`.

## 7. SUMO

SUMO input building, the existing-versus-selected runs and the comparison are built as editor steps
(`sumo_inputs`, `sumo_run`, `comparison`) and were run end to end on the short flow-test clip
(`runs/flowtest/IMG_1480/sumo/`, three seeds each for the existing and the selected plan). The author reports that the
recalculation in SUMO is done, so it is **not listed as remaining work** here. The results of that recalculation are not in this
repository's run folders; the ledger still shows O14 and O18 as open, which should be brought in line with what was done.

## 8. What remains (not including SUMO)

1. Read the signal timings of the whole recording with the signal reader box (added 10 Dec 2026; the timing changes from cycle to cycle), check it against a short hand log, then rerun.
2. Measure more tape points near the north and west stop lines and re-save the ground map; draw the West arrival line so West gets a volume.
3. Read the stopped-speed threshold from the calibrated footage (closes O6) and replace the 5 km/h test value.
4. Decide on the detector: re-run with the UVH-26 model or fine-tune (task T14), and close O7.
5. Confirm queue space L per approach (current values are map measurements, provisional).
6. Fill the decision file (problem rules, signal-head to phase groups, alternatives, MCE weights and scoring; O13) so the later steps unlock.
7. Get the guide's confirmation of D16 to D18 and the congestion formula.
8. Field data collection as in `docs/guides/field_data_guide.md`.
9. Update `docs/project/tasks.json` to match the code, then write the report chapters from `docs/` and the run files.
