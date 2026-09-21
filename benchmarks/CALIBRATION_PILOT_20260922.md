# September 20 calibration recovery pilot

Target: user-confirmed black/red jersey #32. This experiment verifies ball crossings,
not scorer identity, and does not train a model or change production defaults.

## Change and evidence

Added opt-in source-local calibration checkpoints to the trajectory verifier and
offline audit. The initial geometry is held until a later checkpoint; there is no
interpolation or automatic camera tracking. All events still compete for crossing
ownership across checkpoint boundaries. Dynamic calibration bypasses classification
caches, preventing reuse of results computed with stale geometry.

Inspected full-source frames at fixed 60-second intervals from 0 through 480 seconds,
independent of selected edit times. Used original geometry at zero and revised geometry
from the frame at 60 seconds for later proposals. Source 0087 opening changed from
`[808,860,436]` to `[840,890,474]`; corresponding boxes are `[780,392,112,98]` and
`[812,430,112,98]`. No detector thresholds or proposal times were changed. This coarse
two-checkpoint approximation does not determine the exact camera-move time or fully
correct later drift.

Re-ran **all 42 frozen proposals** on the entire source, without using target intervals
for inference. Dense 15-samples/second rim crops independently show edit 2's ball
descending through the opening/net around 186.000–186.133s. The updated verifier finds
186.007837s for the existing 185.8s proposal, previously uncertain. These are AI visual
observations and approximate seek timestamps, not human-confirmed training labels.

## Measured comparison

| Policy | First-frame calibration | Two-checkpoint calibration |
| --- | ---: | ---: |
| Detector-accepted crossing candidates | 3 | 10 |
| All-event selected-time coverage | 95.478% | 95.478% |
| All-event planned clips / review seconds | 26 / 358.280 | 27 / 358.694 |
| Verified-only selected-time coverage | 0% | 51.328% |
| Verified-only edits >=90% covered | 0/2 | 1/2 |
| Verified-only clips / review seconds | 3 / 30 | 10 / 100 |

More accepted crossings do not establish higher precision; only edit 2's recovered
crossing was visually checked in this pass. The other nine accepted candidates still
need outcome review. Strict filtering retains only 13.5% of edit 1, whose multi-action
context matters even if one subsection is not a made basket. **Keep uncertain events.**
No improvement to the full-game 210-clip count or complete #32 reel is claimed.

## Reproduce and continue

Private artifacts live under `dataset/clip_examples/2026-09-20-my-movie/`:
`calibration-review-v2/`, `dense-rim-review-v2/`, `trajectory-pilot-v2/`.
The audit report records exact calibration and input hashes. Run the existing audit
command with the new calibration JSON and a new output directory to reproduce it.

Next: review per-attempt actions and #32 attribution for all 13 edits, assess calibration
on the remaining whole sources, and evaluate a separate game. Do not assign scorer
identity from a rim crossing or reject uncertain plays on the basis of this pilot.
