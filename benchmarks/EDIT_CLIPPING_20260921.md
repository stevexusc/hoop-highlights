# First source-independent edit-clipping pass

Development evidence only. One edited game, four original sources, 15 edit segments
(13 normal-speed targets plus two retimed context segments). No model training,
held-out accuracy, player recognition, or exhaustive basket precision is claimed.

## Method

Scanned each COMPLETE source with the existing rim proposal detector, using the
primary court's hoop box calibrated from source frame zero. Optional trajectory
refinement and VLM verification were disabled (`--proposal-only`). The reference
edit was not used to seed proposals, choose scan windows, or filter predictions.
Runtime: 338.49 seconds, producing 334 proposals. Local outputs and source identities
remain git-ignored in `dataset/clip_examples/2026-09-20-my-movie/auto-v1/`.

Frame checks at 120 seconds revealed modest within-file camera drift, particularly
in the first source. Calibration is provisional; a fixed opening is insufficient
for a future claim of precise trajectory verification over moving-camera footage.

## Results

Targets contain 77.911167 unique selected source seconds. Coverage is time overlap,
NOT shot recall. Review time sums all predicted clip durations, including repeated
footage. Best IoU compares individual target edits to the most overlapping clip.

| Policy | Clips | Selected-time coverage | Edits >=90% covered | Review minutes | Mean best IoU |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline: proposal ±4 seconds | 334 | 91.33% | 9/13 | 44.42 | 0.628 |
| Merge overlaps, cap 20 seconds | 217 | 91.33% | 9/13 | 39.10 | 0.523 |
| Add 2-second lead-in, then merge | 210 | 99.07% | 13/13 | 47.67 | 0.465 |

Overlap merging saves 319 seconds (5.32 minutes, 11.97%) of repeated review while
preserving source-time coverage exactly. It retains every candidate's input index
and status; it does not infer that merged candidates are one shot.

The four baseline under-covered edits (1, 5, 11, 13) all lacked leading footage.
The opt-in two-second lead-in addresses this observed issue, retaining the original
tail and clamping at source start. It adds 3.25 minutes (7.31%) of review relative
to baseline but covers 99.07% of the selected footage; edit 1 still lacks ~0.728s.

We also inspected one- and three-second lead-ins on this SAME development set:
one second covers 96.73% (11/13 edits >=90%); three seconds covers 100% at 51.32
review minutes. Two seconds is a development tradeoff, NOT a blind validated choice.
No production default padding was changed.

Longer merged clips decrease best IoU, so this is improved context coverage and
less duplication, not improved boundary precision. The resulting 210 clips still
greatly exceed the user's selected reel. Unselected footage is UNKNOWN, not negative;
these figures cannot establish false-positive rates or target-player action accuracy.

## Delivered implementation and actual-flow checks

- `hoopclips.clip_examples`: import and evaluation with game/source/timebase checks.
- `hoopclips.clip_plan`: opt-in overlap union and additional lead-in, with provenance.
- `tools/benchmark_edit_clipping.py`: full-source baseline with resumable detector cache.
- `tools/plan_auto_clips.py`: plan and optional direct-original-source FFmpeg rendering;
  refuses existing output directories and checks file identities/range bounds.
- Generated a real-media pilot from the FIRST THREE proposals, without using target
  edits to select them. They became one 18.4-second clip after lead-in/merging.
  FFprobe measured 18.401717s video, 18.400000s audio, 1920×1080 at 59.94fps,
  H.264/AAC, 7,527,424 bytes. Full video/audio decode passed without errors.
  Inspected a six-frame strip from the rendered output.
- Existing app review state and original source/library files were not modified.
  The new planner is a separate CLI path, not silently wired into confirmation UI.
- Final regression suite: **335 passed in 92.74s**, including real-media CLI rendering,
  overwrite protection, interval coverage, source isolation and lead-in bounds.

## Next evidence needed

1. Human action/player and basket-instant labels for the selected plays, plus explicit
   negatives. Appearance alone is not proof of shooting or assisting.
2. Camera-motion-aware calibration before relying on tracked crossing timestamps.
3. Independently score trajectory-refined predictions and target-action filtering.
4. Evaluate on separate games before adopting lead-in or ranking defaults. Keep all
   frames/variants of this game in development, never split its clips randomly.

See `docs/EDIT_EXAMPLES_FOR_AUTO_CLIPPING.md` for reproducible commands.
