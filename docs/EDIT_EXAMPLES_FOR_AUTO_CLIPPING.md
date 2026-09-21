# Human edits as automatic-clipping examples

The September 20 iMovie edit is now a local development set for reproducing the
user's highlight selections from ORIGINAL game footage. It is not a made-basket
classification set. No model has been trained by importing these examples.

## Material and provenance

Local, git-ignored examples:
`dataset/clip_examples/2026-09-20-my-movie/examples.json`.
The import preserves source file identities/paths, exact recovered source intervals,
edit order, rendered duration, speed and recovery-manifest hash. Source videos remain
in the iMovie library; keep that library available. No private video or user paths
should be committed. The recovered full video and individual preview clips remain
in the user's local recovery folder, referenced in the local dataset README.

There are 15 selected edit segments: 13 normal-speed selections and 2 retimed context
segments at 20×. All 15 are preserved, but only the 13 normal-speed intervals are
default boundary-training/evaluation targets. They are not necessarily 13 shots:
adjacent edits may describe a single play. Retimed segments are NOT negative labels.
The human edit selects content; source mappings were mechanically recovered.

On 2026-09-21 the user explicitly confirmed that fast-forward edits 8 and 10 are
out of scope for training. The existing exclusion is therefore intentional, not a
temporary annotation gap: use the 13 normal-speed edits as training/evaluation
targets, retain the other two rows only for provenance, and do not treat their
coverage gaps as detector failures or as negative labels.

## Use and safeguards

```sh
PYTHONPATH=src .venv/bin/python -m hoopclips.clip_examples import-edit \
  --recovery '/path/to/recovery/source-trims.json' \
  --game-id 2026-09-20-my-movie \
  --out dataset/clip_examples/2026-09-20-my-movie/examples.json

PYTHONPATH=src .venv/bin/python -m hoopclips.clip_examples score \
  --examples dataset/clip_examples/2026-09-20-my-movie/examples.json \
  --predictions /path/to/automatic-clips.json \
  --out /path/to/new-report.json
```

The importer refuses overwrites and invalid source/timeline mappings. Prediction
format is `{ "game_id": "...", "timebase": "original_source_seconds", "clips":
[{ "source_id": "ID from examples.sources", "start_s": 10, "end_s": 18 }] }`.
Convert combined-video offsets using source_parts.json before scoring. Matching
file names and sizes is an identity hint, not a cryptographic video identity.

Metrics report union coverage of selected seconds, edit coverage >=90%, best interval
IoU, and total proposed viewing time (duplicates count toward viewing burden).
Whole-game predictions can achieve coverage but poor IoU and huge viewing time.
Precision and made-basket recall are intentionally unavailable: unselected footage
is unknown, and neither event centers nor made/missed outcomes were labelled.
Do not push these rows into the make/non_make manifest or invent midpoint baskets.

## Next implementation loop

1. Run the current detector independently on the four original sources. Do not seed
   detector candidates with the reference trims. Keep outputs in a separate workdir.
2. Convert its clip intervals to source-local predictions and run the scorer above.
   Inspect misses and excessively long clips against the original normal-speed video.
3. Human-review each selected play's made/missed result, basket instant, player, and
   action (shot/assist/other). Merge editing splits into play-level annotations where
   appropriate. Only then create make labels or player-action labels in their existing
   datasets; review explicit negatives separately.
4. Tune proposal recall and clip pre/post timing on this DEVELOPMENT game. The
   reference edit is a desired target, never an input to a purported automatic run.
5. Collect separate games for validation and blind testing. All source parts, nearby
   windows, rendered variants and clips from this game must remain in the same split.
   Do not randomly split these 15 segments into train/test.
6. Require strong coverage AND bounded review duration/boundary error on held-out
   games before claiming automatic-clipping improvements. This single edited reel
   cannot establish generalization or exhaustive shot precision.

Validate source availability, file sizes, range bounds, and scorer sanity:

```sh
PYTHONPATH=src .venv/bin/python tools/verify_clip_examples.py \
  --examples dataset/clip_examples/2026-09-20-my-movie/examples.json \
  --out /path/to/new-validation.json
```

This compares the references against themselves and against empty predictions as
software checks, NOT an automatic-detector benchmark. The first local validation
checked four sources and all 15 intervals, totaling 77.911167 normal-speed selected
source seconds. Results are stored next to the private examples in `validation.json`.

Tests: `PYTHONPATH=src .venv/bin/pytest -q tests/test_clip_examples.py`.

## Independent proposals and less repetitive automatic clips

`tools/benchmark_edit_clipping.py` scans complete original sources using an explicit
source-ID calibration map (`{"source-id": {"box": [x,y,w,h], "opening": [left,right,y]}}`).
Choose the intended court's hoop from source frames, not from reference edit times.
`--proposal-only` disables both trajectory refinement and local VLM; its candidates
are NOT verified baskets. Reference intervals are only read by the final scorer.
Do not apply a fixed hoop box to a moving camera without checking its validity.

```sh
PYTHONPATH=src .venv/bin/python tools/benchmark_edit_clipping.py \
  --examples dataset/clip_examples/2026-09-20-my-movie/examples.json \
  --calibration dataset/clip_examples/2026-09-20-my-movie/auto-v1/calibration.json \
  --out dataset/clip_examples/2026-09-20-my-movie/auto-v1/proposals --proposal-only

PYTHONPATH=src .venv/bin/python tools/plan_auto_clips.py \
  --predictions dataset/clip_examples/2026-09-20-my-movie/auto-v1/proposals/predictions.json \
  --out dataset/clip_examples/2026-09-20-my-movie/auto-v1/planned
```

The opt-in planner combines touching/overlapping candidate windows, up to 20 seconds,
without bridging gaps, mixing source files or discarding uncertain proposals. The
source-time coverage remains unchanged; repeated viewing and file count can decrease.
This is a packaging improvement, not a learned shot classifier. Longer combined
windows can reduce per-edit best IoU even when total coverage is preserved.
`candidate_indices` refer to zero-based indices in the input predictions list, and
`candidate_statuses` retain the corresponding original classifications.

Add `--sources .../examples.json --render` to render the plan directly from original
files into a NEW directory. The renderer uses only the source ID/path/size table,
not reference intervals. It does not overwrite the app's review state or assign
one decision to multiple shots. Clip plans are currently a separate opt-in command;
the existing one-event-per-review-clip pipeline remains unchanged.

For the context-preserving development policy measured on this edit, add
`--lead-in 2`: it extends every candidate's start by two seconds (clamped to zero)
before merging. This needs no reference times at inference. It preserves tails but
can increase viewing time and reduce boundary IoU; it is not a new production default.
The duration cap governs merges, not truncation of existing input clips.
Measured results and limitations: [first improvement pass](../benchmarks/EDIT_CLIPPING_20260921.md).

## Semantic review and safe filter experiments

For the September 20 game, the user confirmed **black/red jersey #32** as the reel
target on September 21. This is a selection preference, not confirmation of the
shooter in every example or a label for other games. Private metadata records the
preference separately; per-event player attribution and shot outcomes still require
review. Fast-forward edits 8/10 remain excluded.

Install the optional local review dependency with `.venv/bin/python -m pip install '.[review]'`.
Create timestamped sheets without changing the human edit labels:

```sh
PYTHONPATH=src .venv/bin/python tools/prepare_edit_review.py \
  --examples dataset/clip_examples/2026-09-20-my-movie/examples.json \
  --out dataset/clip_examples/2026-09-20-my-movie/semantic-review-v2
```

Only normal-speed enabled examples are included. Times label requested source seeks;
they are approximate review aids, not exact decoded-frame PTS or basket instants.
The initial 0.5-second sampling is for action triage. Review denser rim crops before
confirming a crossing. Keep multiple attempts/rebounds as separate events within a
selection. An edit boundary is not necessarily an event boundary.

AI visual observations are private proposals in `semantic-review-v1/observations.json`;
generated `annotations.json` remains an unfilled scaffold. Neither is read by training
or detection. Human-selected intervals remain unchanged. Do not copy inferred jersey
descriptions into the trusted `CandidateEvent.player` field. Human confirmation and
per-attempt timing are still required for semantic ground truth.

To audit the existing trajectory filter on frozen full-source proposals:

```sh
PYTHONPATH=src .venv/bin/python tools/evaluate_candidate_filter.py \
  --examples dataset/clip_examples/2026-09-20-my-movie/examples.json \
  --events dataset/clip_examples/2026-09-20-my-movie/auto-v1/proposals/events.json \
  --calibration dataset/clip_examples/2026-09-20-my-movie/auto-v1/calibration.json \
  --source-id 8743598462c7300bf25cc1ae \
  --out dataset/clip_examples/2026-09-20-my-movie/trajectory-pilot-v2
```

Omit `--source-id` for all sources. The tool preserves uncertain events, saves diagnostics,
and compares all-event versus verified-only plans using the same 2-second lead-in and
20-second merge cap. Reference intervals are consulted only for scoring. Existing output
directories are refused. This is an offline experiment, not a production behavior change.

### Camera movement and dense rim review

Calibration entries may use `checkpoints` instead of a single `box`/`opening`:

```json
{"checkpoints": [
  {"at_s": 0, "box": [780,392,112,98], "opening": [808,860,436]},
  {"at_s": 60, "box": [812,430,112,98], "opening": [840,890,474]}
]}
```

Times are source-local, strictly increasing and must start at zero. The latest checkpoint
at or before a candidate trigger is held throughout that candidate's analysis. Pick
checkpoints from regularly sampled source frames, not basket labels. Camera movement
inside an analysis window is not corrected. Geometry changes bypass verification caches;
they do not partition the proposal list or bypass nearest-proposal ownership checks.

For close-up review, `prepare_edit_review.py` accepts `--crop X Y WIDTH HEIGHT` and
`--step 0.0666666667`. Crops are validated against original dimensions and keep their
aspect ratio in sheets; metadata retains crop and source-time sampling details.
This is a review aid, not an automatic labeler. Basket timestamps inferred from sheets
are approximate and player attribution must be checked in full-frame footage.
See [calibration pilot results](../benchmarks/CALIBRATION_PILOT_20260922.md).
