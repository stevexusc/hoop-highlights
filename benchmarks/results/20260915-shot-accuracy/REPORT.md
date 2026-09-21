# Shot accuracy implementation — 2026-09-15/16

Status: implementation, full-game detection/cutting, and emitted-media validation complete.
Held-out precision and live browser visual validation remain unverified.

## Changes and evidence

- Reproduced the old output: 111 review clips, 7/13 manual marks within one second.
  Five of the six unmatched marks had no covering clip; one was covered but mistimed.
- Inspected eight-second contact sheets around all ten development cases, and source
  overviews sampled at 5%, 50%, and 95% of every part. Camera framing differs by part.
  The browser's equal-resolution box reuse was incorrect for this recording. For example,
  the principal hoop moves from about x=540 in part 1 to x=1080 in part 2 (zero-based).
- Added independent per-part calibration and optional physical-opening geometry.
  `benchmarks/shot_geometry_20260809.json` contains measured spatial calibration from
  the source overviews. These coordinates are recording-specific, not human shot predictions.
- Fresh discovery in 20-second windows found a proposal near each of the six previously
  unmatched moments and four known plays. Tests now verify discovery directly without
  supplying mark timestamps as detector candidates. Several tracks remain uncertain.
- Added staged temporal windows, a 30-fps retry, crossing interpolation, status/reasons,
  reusable masks/tracks, and duplicate-plane handling. A six-case experiment using
  30-fps tracking recovered clear crossings in four cases that were inconclusive at 15 fps.
- Clips anchor on verified crossings; original event time and manual attribution remain
  intact. Explicit source boundaries prevent including unrelated footage from the next file.
- Recuts stage first, archive old media/state, and remap only unique event identities.
- Benchmark precision/F1 are unavailable for incomplete labels. The previous reported
  6.3% precision is not a valid global accuracy estimate for an incomplete mark set.
- Added review status filters/counts and configuration-bound resumable verification.

## Tests and runtime verification

- Baseline: 253 passed.
- Final combined suite: **296 passed in 90.90 seconds**, including ten new fresh-discovery
  cases on the private footage, configuration-bound cache reuse, per-part opening
  validation, scoped matching at range boundaries, and the actual output-verifier command.
- Variable-frame-rate and near-file-start timing tests pass. A deliberately sparse
  roughly 3.3-fps source stays uncertain rather than manufacturing crossing evidence.
- Regression tests cover delayed baskets, conflicting tracks, empty evidence, decoding
  failures, boundary clips, timestamp/source offsets, legacy serialization, recut review
  preservation, failed encodes, matching optimization, incomplete label scope, and cache
  invalidation. JavaScriptCore executes per-part editing/calibration/filter helpers and
  compiles the complete UI script. HTTP tests exercise upload/detect/cut/review/assemble.
- Browser visual automation was unavailable: `No browser is available`; the documented
  recovery check returned `[]`. No visual browser completion is claimed.

## Full-game run and recovery

Output: `benchmarks/results/20260915-shot-accuracy/full/`. Original
`out-20260802-player15/` review results and labels have not been replaced.

The first full run stopped partway through part 5 (one-based) when the session ended.
On 2026-09-16 the audit resumed from saved source scans and 549 recorded trajectory
decisions. The one-time `--adopt-legacy-diagnostics` migration checks source signatures,
geometry, proposal identity, completed retry policy, and stored crossing interpolation.
It does not derive predictions from human labels. Subsequent runs resume automatically
using the versioned verification key and serialized result in each diagnostic record.

Current runnable command:

```sh
PYTHONPATH=src .venv/bin/python tools/shot_accuracy_audit.py \
  --full --calibration benchmarks/shot_geometry_20260809.json \
  --out benchmarks/results/20260915-shot-accuracy/full
```

## Completed media checks and remaining limits

- All **1,001 MP4s** passed duration (within 0.2s of the requested bounds), event identity,
  cutting-anchor, and source-part boundary checks; `full/output_verification.json` has
  zero errors. Twenty-one source-edge clips are explicitly marked shortened.
- All 13 labelled moments have covering clips. Their matched clips retain **3.67–4.08s**
  after the mark; mean absolute anchor error is **0.178s**. The previously mistimed
  2254.7s play now has 4.08s afterward, versus about 0.62s in the original clip.
- Inspected emitted full-clip contact sheets for all six recovery cases and four known
  plays. Shot approach/release and aftermath are present. Close-up strips confirm the
  baskets in the still-uncertain 1601.1s and local 214.1s cases; these remain explicit
  tracker limitations, not proven misses. No human result was injected into predictions.
- `full/verification-frames/` contains full-clip and rim-detail sheets. For the 3374.2s
  case, inspect active-hoop clip 652: clip 653 has an even closer uncertain proposal on
  the other hoop, so timestamp-only matching selects it. Both clips cover the same moment;
  the active hoop has a tracked crossing. This is a limitation of time-only labels.
- Resumed detection took **1,330.80s (22.18 min)**, reusing 549 completed trajectory
  decisions; cutting took **877.85s (14.63 min)**. Combined resumed wall time was 36.81 min.
  This is not a cold-run performance measurement: earlier scanning/checking work is excluded.
- The clips total about **132.8 minutes** of encoded media. Tracked-only requested windows
  total 18.77 minutes; uncertain windows total 113.90 minutes, against 92.43 minutes of
  source footage. Overlapping uncertain candidates are a substantial review cost.

Sampled positive cases do not establish precision or generalization. The human labels
are incomplete; a held-out exhaustive precision benchmark remains unavailable. Live
browser visual testing remains limited by the unavailable browser connection. The next
evaluation should label held-out contiguous windows exhaustively and measure both
tracked precision and uncertain-review burden before tuning thresholds or claiming
production accuracy. Human review of the new output and migration of existing decisions
were deliberately not performed on the user's original review set.

## Full-game detection results

The fresh eight-part scan produced **1,001 candidates: 142 tracked crossings and 859
uncertain observations**. Optimal one-to-one matching covers **13/13** human marks within
one second (old output: 7/13). Restricting matching to tracked crossings covers **11/13**;
the marks at 1601.1 and 1784.6 seconds remain uncertain. These are development-label
results, not held-out accuracy. Precision is deliberately unavailable.

The six previously unmatched moments, using the visually identified active hoop:

| Human mark (merged seconds) | Anchor error (seconds) | Outcome |
| --- | ---: | --- |
| 1183.0 | -0.114 | Tracked crossing |
| 1601.1 | -0.283 | Uncertain; available for review |
| 1932.8 | -0.205 | Tracked crossing |
| 2254.7 | +0.085 | Tracked crossing |
| 3374.2 | -0.189 | Tracked crossing |
| 4787.6 | -0.291 | Tracked crossing |

All four known plays also have fresh full-run proposals within one second. Local
214.1 seconds remains uncertain (+0.300s); 345.6, 554.4, and 679.2 have tracked crossings
at +0.312s, +0.213s, and +0.545s relative to their fixture marks. Human shot/assist roles
are not inferred from these detector results or transferred by new clip index.

Review workload is a material limitation: retaining all uncertainty increases the queue
from 111 clips to 1,001. The tracked-only view has 142 clips, but omits two of the 13
labelled moments and one of the four known plays. Do not describe candidate recall alone
as improved make precision or a uniformly faster review workflow.

The standalone emitted-media validation command checks every MP4 duration, event identity,
anchor, and source-part boundary, and optionally renders matched review clips:

```sh
PYTHONPATH=src .venv/bin/python tools/verify_shot_output.py \
  --workdir benchmarks/results/20260915-shot-accuracy/full --render
```

The four original manifests (`candidates.json`, `clips.json`,
`manual_benchmark_report.json`, `source_parts.json`) were compared byte-for-byte with
the baseline snapshots after implementation and remain unchanged.

## Pre-publication review correction

The new uncertainty filter exposed a legacy dataset assumption: all clips left in review
were exported as negative examples. A two-clip reproduction confirmed that keeping one
clip incorrectly labelled the untouched uncertain clip `non_make`. Export now requires an
explicit human Deny decision; unmarked/hidden/unavailable clips are excluded. Deny-only
submission, corrections, identity-safe recuts, real HTTP export, and the JavaScript request
payload have regression tests. This correction does not change detection or the full-game
timing results above. Original user datasets have not been rewritten by this task.
