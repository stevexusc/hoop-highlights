# Shot detection and clip accuracy: implementation plan

Created: 2026-09-15, Australia/Sydney. Updated: 2026-09-16.
Status: implementation, 296 passing tests, full-game audit, and media validation complete.
Live browser visual QA and held-out precision remain explicitly unverified; see the report.

Implementation progress and measured outcomes are recorded in
`benchmarks/results/20260915-shot-accuracy/REPORT.md`.

## 1. Objective and execution brief

Improve the local fixed-camera basketball workflow so it finds more genuine made
baskets, identifies when the ball actually crosses the hoop, and cuts clips that show
the shot and its completion. Preserve human review and existing player annotations.

The immediate implementation should extend the existing rim/trajectory pipeline.
Do not introduce a new ML framework, model training, or a cloud service as the first step.
First measure where known shots disappear, improve temporal verification, retain
crossing timestamps, and validate the resulting clips on real footage.

This document is a handoff for a future implementation task. The request that created
it authorized writing the plan, not running a new full-game scan or replacing results.
When asked to implement it, proceed through the phases below and record evidence.

### Read first

- `src/hoopclips/detectors/rim.py`: candidate generation, cache, cooldown.
- `src/hoopclips/detectors/passthrough.py`: cropped frames, blob tracking, rejection.
- `src/hoopclips/events.py`: serialized event contract.
- `src/hoopclips/pipeline.py`: per-part offsets, multi-hoop dedupe, clip cutting.
- `src/hoopclips/manual_benchmarks.py`: ground truth and accuracy reporting.
- `src/hoopclips/webapp/server.py` and `index.html`: options, review, benchmark display.
- `src/hoopclips/annotations.py`: scorer and Player 1 role persistence.
- `tests/test_known_plays.py`, `tests/test_passthrough.py`, `tests/test_progress.py`.
- `benchmarks/known_plays.json` and the current output manifests described below.

## 2. Verified baseline and limits of the evidence

Repository: `/Users/stevex/work/project/hoop-highlights`.
HEAD during inspection: `09c8627`. The working tree contains extensive existing changes
and untracked source, tests, private footage, and results. HEAD alone does not identify
the inspected implementation. Preserve this work and capture the starting diff.

The full test suite passed during inspection:

```sh
PYTHONPATH=src .venv/bin/pytest -q
# 253 passed in 32.99s
```

Current output directory: `out-20260802-player15/`.

- `candidates.json` contains 111 events; `clips.json` contains 111 clips.
- `source_parts.json` lists both hoops for all eight video parts.
- There are 16 `rim_part*/rim_scan.json` caches, one for each part/hoop.
- The saved `manual_benchmark_report.json` reports 13 marks, 7 matches within
  +/-1 second, recall 0.538, precision 0.063, F1 0.113.
- Do not present that precision as established make-detection precision: the 13 marks
  may be a selected player's highlights or an incomplete set of all made baskets.
- `handover.md` predates the current results. Its statements about 47 clips and
  second-hoop coverage on only one part are stale. Do not repeat or act on those claims.
- No fresh visual review or detector rerun was performed during this inspection.

### Concrete regression cases

Times below are seconds on the merged timeline. Part indices are zero-based.
Raw proposals were reconstructed from existing cached pixel counts using the current
`RimDetector.events_from_timeline`; they are not proof that the object was a made shot.

| Human mark | Part | Local mark | Nearest raw hoop-2 proposal | Proposal minus mark | Current clip covers mark? |
|---|---:|---:|---:|---:|---|
| 1183.0 | 1 | 360.173 | 358.8 | -1.373 | No |
| 1601.1 | 2 | 283.383 | 277.4 | -5.983 | No |
| 1932.8 | 2 | 615.083 | 614.7 | -0.383 | No |
| 2254.7 | 2 | 936.983 | 937.1 | +0.117 | Yes, current clip 42 |
| 3374.2 | 4 | 995.914 | 994.8 | -1.114 | No |
| 4787.6 | 7 | 88.695 | 89.9 | +1.205 | No |

For 2254.7, the retained trigger is 2251.317334, from the other hoop's proposal.
The default clip ends at 2255.317334, only about 0.62 seconds after the human mark.
The nearby hoop-2 proposal is absent from the final results. Verify the actual play
visually before deciding which trigger or hoop owns it.

Five of the six unmatched marks have a hoop-2 proposal within roughly 1.4 seconds.
This suggests a verification/timing problem worth investigating; it does not establish
why each proposal disappeared. Check filter results, geometry, dedupe, cache provenance,
and the frames. The 1601.1 case also needs candidate-generation investigation.

Four additional reviewed makes in `benchmarks/known_plays.json` must remain covered:
part 5 local triggers 214.1, 345.6, 554.4, 679.2. Their Player 1 roles are respectively
assist, shot, assist, shot. The existing test exercises the filter at supplied trigger
times; it does not prove that end-to-end detection discovers these plays.

## 3. Engineering decisions and constraints

1. Keep all footage and diagnostics local. No external upload or paid verification.
2. Pilot the known cases and a negative sample before processing all eight parts.
3. Use a fresh output directory for experiments. `pipeline.cut` currently deletes
   matching review clips in its target directory before recutting.
4. Do not overwrite the user's review decisions, original manifests, or dataset labels.
5. Keep player visibility, shooter identity, and shot outcome independent. A detected
   basket or visible #15 is not evidence that #15 shot or assisted.
6. Preserve manual timestamps and legacy event loading. Automated timing refinement
   must not move imported timestamps or erase their provenance.
7. A failure to track a ball is not by itself evidence of a miss. Record uncertainty.
8. Do not inject human mark times into detector predictions or tune every parameter
   on the same four positive examples. Use separate evaluation footage/windows.
9. Do not commit, push, publish, or broadly stage this dirty tree without authorization.

## 4. Phase A — reproducible baseline and rejection diagnostics

### A1. Capture baseline

- Record HEAD, `git status --short`, the existing diff, source signatures, detector
  parameters, frame rates, geometry, and cache versions in a new run directory.
- Store baseline predictions and metrics there without changing the current results.
- Identify manual-label scope: all baskets, selected player, or selected examples.
  Treat unknown scope as incomplete until verified.
- Use existing cached timelines to reproduce raw proposals cheaply. Check their
  signatures before reuse; cache presence alone is insufficient evidence of validity.
- Visually inspect short source windows around the six cases above and four known
  plays. Record release, hoop crossing, completion where visible, hoop identity,
  occlusion, and whether the mark actually represents a made basket.

### A2. Add structured detector diagnostics

Add an optional diagnostics sink to the rim/filter path. Keep normal callers working.
Persist a dedicated `shot_detection_diagnostics.jsonl`; the existing
`selection_evidence.jsonl` is for player spotlight learning and has a different schema.

Record at least:

- Schema version, run ID, detector/config version, source signature, part and hoop ID.
- Proposal identity, local trigger time, merged trigger time when available.
- Analysis start/end, sample rate, actual decoded frame count and geometry.
- Outcome: `verified_make`, `uncertain`, or `rejected`.
- Reason such as extraction failure, no usable ball blobs, fragmented track,
  no crossing observed, off-gate track, competing crossing, or verified crossing.
- Track frame indices/times, gate coordinates, crossing time and confidence if found.
- Final inclusion, exclusion, or duplicate relationship, with the responsible stage.

Reasons must describe observations. For example, use `no_crossing_observed` rather than
claiming `miss` when the ball was occluded. Include optional local crop references for
the pilot; avoid dumping every full-resolution frame of a whole game.

Deliverable: a case table showing the precise stage and observed reason for each loss.

## 5. Phase B — longer temporal evidence and usable crossing times

### B1. Reuse decoded evidence efficiently

The filter currently samples 15 fps over trigger-0.4 to trigger+1.1 seconds. For every
unsuccessful plane offset it repeats transient-mask and component work. Before extending
windows, compute masks/blobs once and reuse them across plane evaluations. Keep memory
bounded per candidate or overlapping group; do not retain an entire game's frames.

Use a staged analysis policy as an initial experiment:

1. Try the existing short window for easy candidates.
2. If inconclusive, expand to trigger-1.0 through trigger+4.0 seconds, clamped to source.
3. Where sampling demonstrably loses a fast ball, test 30 fps on the short region.
   Duplicating low-frame-rate input is not additional evidence.

These are starting parameters, not validated final defaults. Measure runtime and errors.
Longer windows can capture another shot; associate crossings with the proposal's track
and report ambiguity instead of accepting any crossing anywhere in the window.
Verify that the persistence mask still works as window length and occlusion change.

### B2. Return a crossing timestamp

Extend `BallTrajectory` to retain the before/after observations for the selected crossing
and an interpolated crossing time or frame position. The current return value contains
only frame count, crossing x, and confidence.

For a crossing between two sample frames, interpolate using the same vertical fraction
already used for `crossing_x`. Convert to source time using the extraction start and
sample timestamps. Validate ffmpeg fps-filter timestamp alignment against a known
fixture, including a seek near the start; do not assume arbitrary source PTS equals
`frame_index / source_fps` on variable-frame-rate footage.

Store both the original proposal time and refined crossing time. Prefer an additive
contract such as optional `trigger_t`, `crossing_t`, `verification_status`, and provenance
fields while retaining `t` as the legacy proposal/manual timestamp. A small helper can
provide the effective automated clip anchor (`crossing_t` when verified, otherwise `t`).
Document the chosen contract and migrate all relevant consumers together.

- Old JSON must load with defaults; old manual events must behave as before.
- Offset every source-local time exactly once in `detect_video_parts`.
- Preserve source part and hoop attribution through sorting/dedupe.
- Do not use refined timestamps or changing list indices as durable annotation IDs.

### B3. Represent uncertain cases honestly

Keep verified makes and uncertain candidates available for human review, visibly
distinguished. Exclude candidates only under a documented, tested rejection rule with
sufficient observed evidence. A failed extraction remains reviewable and labelled.
Do not label every retained uncertain event a confirmed made basket in the UI or metrics.

Evaluate verified-only precision and inclusive review recall separately. Report the
extra review count/time so improved recall cannot hide an unusable queue.

## 6. Phase C — clips that contain the action and outcome

Update `pipeline.cut` to use the effective anchor while preserving explicit pre/post
options. Initially retain the existing 4-second pre/post defaults around a verified
crossing. For uncertain candidates retain the fallback trigger window and status.

Record explicit actual `start`, `end`, anchor time, trigger time, crossing time, source
part, verification status, and any boundary truncation in `clips.json`. Audit consumers
that currently infer relative event position from `t`, `pre`, or filename.

An event near a source-part boundary requires explicit handling: do not silently show
an unrelated next file as shot completion. Mark truncated evidence and preserve a
compatibility policy for recordings known to be continuous. Detection itself is per-part
and cannot infer an unseen crossing beyond the part without additional evidence.

For the pilot, visually verify that clips show approach/release where present in the
window, crossing, and at least one second of visible aftermath when footage exists.
If release is still cut off, record that failure and test an earlier start; defer a new
release detector until evidence shows fixed pre-roll is insufficient.

Use source identity plus a stable proposal ID to reconcile reviews. Match legacy records
through retained original time/source provenance where unambiguous. If two records could
match, preserve both old records for explicit review; never transfer roles by index.

## 7. Phase D — geometry and proposal gaps

Do this after timing diagnostics so several variables are not changed simultaneously.

### D1. Decouple crop bounds from hoop geometry

The current filter uses `rim_box[3]` as its crossing plane and searches +/-12 pixels.
Introduce optional hoop-opening geometry inside the crop: opening endpoints or a centre,
width, and plane y. Keep legacy boxes as a fallback; expose fine calibration in the UI
only if the pilot shows box placement causes failures.

Use opening width for ball scale/gate calculations, and crop bounds only for extraction.
Validate image coordinates, crop transforms, resizing, and per-part/per-hoop persistence.
Do not silently replace manually adjusted geometry with inferred geometry.

### D2. Investigate discovery and premature merging

For the 1601.1 mark, inspect colour samples and frames, exact hoop location, proposal
thresholds, and three-second cooldown grouping. The current cooldown keeps the strongest
pixel peak before trajectory verification and can collapse a rattle or a separate putback.

If confirmed by evidence, retain alternative nearby peaks until track-level verification,
then merge observations of the same crossing. Do not simply remove all cooldowns.
Similarly audit the one-second cross-hoop dedupe: preserve distinct tracked plays and
prefer verified evidence over a heuristic pixel confidence. Keep identity of merged inputs.

Do not globally lower colour thresholds without measuring known negatives and held-out
footage. Any predicate change must invalidate affected scan caches. The current signature
lists the original colour constants but does not fully encode the added red-panel rule;
use an explicit predicate/config version covering all pixel-count behavior.

## 8. Phase E — trustworthy evaluation

Extend benchmark metadata to identify label scope and exhaustively labelled time ranges.
Legacy marks should default to scope unknown, not automatically exhaustive.

Report separately:

1. Proposal recall: did discovery nominate the known shot?
2. Verification recall: did it survive, and with which status?
3. Timestamp error: absolute crossing-time error against visually checked marks.
4. Clip coverage: does the clip contain the mark, release, and completion?
5. Verified-make precision on exhaustively reviewed windows only.
6. Review workload: verified/uncertain/rejected counts, duplicates, review clips per minute.
7. Runtime: decode/filter/cut time and cold versus cached behavior.

Use deterministic one-to-one event matching. The present scorer chooses a nearest unused
prediction for each truth in input order; this can lose valid matches in overlapping
windows. Use a maximum-cardinality matching with timing error as the tie-break objective,
and include an adversarial regression case. Do not widen the match tolerance merely to
improve the displayed score; keep the existing +/-1 second result for comparison.

Build an evaluation sample containing misses, rim rattles, off-hoop balls, hands/faces,
foreground red objects, occluded makes, red/white balls, and both hoops. Reuse already
reviewed examples where available; do not manufacture human labels from detector output.
Use a separate game or withheld contiguous windows for the final accuracy check.

## 9. Test and runtime verification checklist

### Focused behavioral tests

- A make crossing 2-4 seconds after an early proposal remains reviewable and is retimed.
- Occluded or fragmented track becomes uncertain rather than a proven miss.
- Off-gate descent, foreground ball, and rim clank do not become verified makes.
- Multiple crossings in an expanded window are associated or marked ambiguous.
- Crossing interpolation, seek start, source-end clamp, and sparse frames are correct.
- Expanded-window background removal does not erase a valid rotating red panel.
- Legacy events load; manual timestamps/roles survive; optional timing fields round-trip.
- Multi-part offsets apply to every timestamp exactly once; both hoop IDs survive.
- Duplicate rattle observations merge while a separate putback remains recoverable.
- Clip files and metadata agree on duration/anchor; uncertainty is visible in review.
- Existing annotations stay attached when event order or refined timing changes.
- Incomplete truth does not yield misleading precision; matching handles overlap cases.
- Cache keys change for segmentation/config changes and reuse compatible scans.

Suggested focused command, extended with any new test modules:

```sh
PYTHONPATH=src .venv/bin/pytest -q \
  tests/test_passthrough.py tests/test_rim_units.py tests/test_known_plays.py \
  tests/test_progress.py tests/test_clips_json.py tests/test_manual_benchmarks.py \
  tests/test_webapp.py tests/test_clip_shooters.py
```

Then run the full suite and `git diff --check`. Do not treat unit tests as proof of real
accuracy. The four known-play filter regressions must pass, and a new end-to-end pilot
must discover those plays without supplying their timestamps as predictions.

### Runtime pilot and scale-up

1. Run baseline and changed pipeline over identical source windows/configurations.
2. Inspect the six problematic marks, four known plays, and selected negative windows.
3. Save before/after metrics, crossing evidence, and local preview clips in the new run.
4. Exercise the browser path: per-part geometry, detection, uncertainty display, playback,
   keep/reject, role labels, and benchmark display. Use an isolated workdir/server.
5. Once the pilot passes, process all eight parts with bounded memory and progress for
   verification as well as initial scanning. Save resumable intermediate results.
6. Compare full-run review burden and held-out accuracy. Only then prepare migration of
   the user's current review set with a reversible, verified annotation mapping.

Optional VLM verification is not on the critical path. Its current offsets are only
0.0, +0.3, -0.3 seconds around the trigger. If enabled during evaluation, point it at
refined timing and record its contribution separately; do not let it confound the CV
comparison or silently make network calls.

## 10. Acceptance criteria and delivery

Required evidence before describing the improvement as complete:

- Every one of the six cases has a visually supported explanation and stage trace.
- Every visually confirmed make among them is present in a review clip, or an explicit
  remaining limitation is reported; unresolved misses mean the full objective is open.
- All four existing known makes survive end-to-end discovery and verification.
- Verified crossing timestamps meet +/-1 second on the checked pilot marks; report
  individual errors and distribution, not just an aggregate score.
- Inspected clips contain the completed basket and at least one second afterward where
  footage permits. Any missing release or truncated source boundary is documented.
- Held-out confirmed-make recall does not regress. Report precision and review burden
  on comparable, exhaustively labelled windows; do not claim a gain from keep-all alone.
- Old event files and reviewed player roles remain readable and correctly associated.
- Focused and full tests pass, and the actual browser/review flow has been exercised.
- Runtime and memory remain bounded; report measured pilot/full-run times. If the full
  run cannot finish, state the exact barrier and preserve resumable work.

Deliver:

- Scoped source/test changes and concise README/architecture updates for actual behavior.
- `benchmarks/results/<run-id>-shot-accuracy/` with config, diagnostics, metrics, and a
  before/after report. Keep private clips/crops out of version control by default.
- A progress log or updated handoff recording completed phases, decisions, commands,
  observed results, unresolved cases, and the exact next runnable step.
- A final summary of recovered shots, timing/clip improvements, false-positive impact,
  test results, runtime evidence, and limitations. Distinguish measured results from goals.

Suggested implementation sequence: diagnostics and baseline -> timing/filter pilot ->
event/clip integration -> geometry/discovery fixes justified by evidence -> evaluation
and full-game verification. Keep one owner for overlapping event and pipeline contracts.
