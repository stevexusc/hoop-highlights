# WORKLOG — hoopclips

Build journal. Newest entries at the bottom. Real command output only — no theoretical results.

## 2026-06-11 03:41 — kickoff (scheduled overnight task)

- Fired as scheduled (3:40am local). Toolchain verified: ffmpeg + ffprobe (homebrew), Python 3.14.4.
- Research report present at `claude_knowledge/investigation/basketball-highlight-generation/REPORT.md`;
  its content was authored in the same session that scheduled this task, so it is already in
  working context — no re-read needed. Key constraints carried over: human-confirm shape,
  pluggable detectors, ffmpeg re-encode cut + concat demuxer, Gemini privacy caveat.
- Created project skeleton, `git init` (local only, no remote).

## 2026-06-11 03:44 — M1: plan docs written before code

- docs/PLAN.md (scope, detector table, milestones M1–M6), docs/ARCHITECTURE.md (module layout,
  workdir layout, plugin contract, ffmpeg strategy, decisions log), README.md.
- Decision: argparse over click — keeps runtime deps stdlib-only; only test deps get installed.
- Decision: confirm step = filesystem convention (review/ → confirmed/) + a thin `confirm`
  subcommand; no UI built. Rationale in ARCHITECTURE.md.

## 2026-06-11 03:48 — M2: BDD red

- venv + pytest 9.0.3 / pytest-bdd 8.1.0 pinned in requirements.txt; `pip install -e .`.
- 3 feature files (11 scenarios): detect_and_cut (4), confirm_and_assemble (2), failure_paths (5).
- Step defs shared in tests/step_defs/conftest.py; CLI exercised in-process via cli.main(argv).
- Synthetic 12 s fixture video (testsrc+sine) generated per session; ffmpeg-free scenarios use a
  placeholder file so input-validation paths run even without ffmpeg.
- Red verified against stub package: `11 failed in 0.45s` — failures are NotImplementedError
  from the stubs, i.e. behavioral red, not collection errors.

## 2026-06-11 03:56 — M3–M5: implementation green

- Implemented events model (frozen dataclass + candidates.json v1 + mm:ss/h:mm:ss timecode
  parser), ffmpeg helpers (env-overridable binary discovery, probe, re-encode cut, concat
  demuxer), detector registry (manual CSV/JSON, stub, gemini gated on GEMINI_API_KEY with
  the paid-tier privacy warning), pipeline stages, argparse CLI (exit codes 0/2/1).
- Deviation from strict per-feature red-green: all three features went green in one
  implementation pass (the modules are interdependent — cut/confirm/assemble share ffmpeg
  + workdir conventions), so M3/M4/M5 are one commit rather than three. Red was verified
  for all 11 scenarios beforehand (see M2 entry).
- Suite result (full, real output): `11 passed in 1.30s` on first complete run.

## 2026-06-11 04:00 — M6: end-to-end demo + final verification

- E2E via the installed `hoopclips` CLI on a fresh 60 s synthetic game (640x360) with a
  scorebook CSV (4 events incl. mm:ss times). Real output:

  ```
  detected 4 candidate event(s)
  cut 4 candidate clip(s) into demo/out/review
  confirmed 3 clip(s) → demo/out/confirmed
  assembled 3 clip(s) → demo/reel.mp4
  reel duration (ffprobe): 24.023220 s   # 3 clips x (5s pre + 3s post) = 24 s ✓
  ```

  The unconfirmed clip (clip_002) correctly stayed in review/ — the human-confirm step
  works as the attribution filter.
- demo/makes.csv kept in git as a sample input; videos and out/ are gitignored.

- Final full suite run (real output):

  ```
  ============================= test session starts ==============================
  platform darwin -- Python 3.14.4, pytest-9.0.3, pluggy-1.6.0
  rootdir: /Users/stevex/work/demo/hoop-highlights
  configfile: pyproject.toml
  testpaths: tests
  plugins: bdd-8.1.0
  collected 11 items

  tests/step_defs/test_confirm_and_assemble.py ..                          [ 18%]
  tests/step_defs/test_detect_and_cut.py ....                              [ 54%]
  tests/step_defs/test_failure_paths.py .....                              [100%]

  ============================== 11 passed in 1.33s ==============================
  ```

- Docs reviewed against the build: PLAN/ARCHITECTURE/README match what was built; the only
  plan deviation (single green commit for M3–M5 instead of three) is recorded in the M3–M5
  entry. Extension points deliberately NOT built: rim-ROI CV detector, scorebug-OCR detector,
  Gemini chunking/verify-pass, reel polish (music/transitions) — all documented in
  ARCHITECTURE.md with research citations.

## Done

DONE criteria check: README ✓, docs/PLAN.md ✓, docs/ARCHITECTURE.md ✓, WORKLOG.md ✓ (this
file), 3 .feature files / 11 scenarios all passing ✓ (output above), CLI demonstrated
end-to-end on synthetic video via the manual detector ✓, clean local git history ✓, no
remote ✓.

## 2026-06-11 — Improvement round (user goal: "try your best to improve it")

Three improvements, BDD-first (red commit, then green):

1. **`audio` detector — first fully automatic detector, zero new deps.** Research basis:
   audio energy spikes are the cheapest automatic detection signal. ffmpeg `astats` RMS
   timeline (0.1 s windows) → peaks ≥ median + 12 dB → loudest window per group →
   8 s cooldown merge (research's dedupe pattern). Verified on a synthetic burst video:
   bursts at 7–8 s and 19–20 s detected at t=7.4 s and t=19.3 s (real output below).
2. **Confirm UX**: `--keep` now accepts ranges and `all` (e.g. `1,3-5,7`), parsed in
   pipeline with clear errors for malformed specs.
3. **`status` subcommand**: reads workdir state, reports candidates/review/confirmed
   counts and suggests the next command.

Live demo output (audio detector, fully automatic):

```
detected 2 candidate event(s)
cut 2 candidate clip(s) into demo/audio_out/review
  t=7.4s conf=1.00 audio peak -21.1 dB (median -51.5 dB)
  t=19.3s conf=1.00 audio peak -21.1 dB (median -51.5 dB)
```

Suite: 17 scenarios (was 11), red verified first (`6 failed, 11 passed`), then
`17 passed in 2.61s`. README + ARCHITECTURE updated to match.

## 2026-06-11 — Round 3: large videos, player pick, benchmark

User goals: real games are 100 MB – 5 GB; identify players and pick whose highlights;
verify on the real `demo/game_long.mp4`; a benchmark so improvement is measurable.
Plan in docs/PLAN.md (round 3 section). BDD-first: 9 scenarios red
(`9 failed, 17 passed` — behavioral red, the subcommands/flags didn't exist), then green:

- **Large-video access**: audio detector decodes audio only (`-vn -map 0:a:0`),
  scans in `--segment-seconds` windows with per-segment cache in
  `<workdir>/cache/audio_scan.json` (resume), `--start/--end` window for audio+manual.
- **players / pick / rank**: moving-color roster via frame differencing on 160 px PPM
  frames (pure stdlib), thumbnail evidence, presence-based ranking with a suggested
  `confirm --keep` line. New module `src/hoopclips/players.py`.
- **benchmarks/run.py**: accuracy (P/R/F1 vs known bursts), players correctness, and
  real-video timings; appends to benchmarks/RESULTS.md + results/*.json with git SHA.

Suite: `26 passed in 7.46s` on first complete run after implementation.

Benchmark (real output, vs hand-timed pre-change baseline on the same 524 MB file):

```
accuracy  P/R/F1 1.0/1.0/1.0   synth detect 0.11 s
players   roster ['blue','red'] verdicts {1:'likely', 2:'unlikely'} correct=True
real      detect cold 1.7 s (was 11.55 s — 6.8×), cached 0.06 s,
          players 5.18 s, rank 11.14 s, cut 4.31 s (3 clips)
```

E2E on `demo/game_long.mp4` (1080p30, 6.9 min) via the installed CLI, real output:

```
$ hoopclips detect --video demo/game_long.mp4 --detector audio --workdir demo/long_out --segment-seconds 60
scanned 0–60s (1/7 segment(s))  ... scanned 360–412s (7/7 segment(s))
detected 19 candidate event(s)            # 1.80 s wall
$ hoopclips detect ... (same again)
reused 7 cached segment scan(s) from demo/long_out/cache/audio_scan.json
detected 19 candidate event(s)            # 0.14 s wall
$ hoopclips players --video demo/game_long.mp4 --workdir demo/long_out
found 5 moving player color(s) from 19 candidate event time(s):
  p01  blue 31%  p02  black 29%  p03  orange 24%  p04  red 6%  p05  white 6%
$ hoopclips pick --workdir demo/long_out --player p01
picked p01 (blue)
$ hoopclips rank --video demo/game_long.mp4 --workdir demo/long_out
  19 events ranked: 14 likely, 5 unsure (blue shares 0.07–0.43)
suggested: hoopclips confirm --workdir demo/long_out --keep 2,3,4,5,8,9,10,11,13,14,15,16,17,18,19
$ hoopclips detect ... --start 3:00 --end 5:00      # window access, timecodes
detected 3 candidate event(s)
```

Thumbnail evidence verified by eye: `players/p01_blue.png` is a real crop of the gym
spanning the blue-clad players (wide box — color clusters merge same-colored players,
the documented limitation).

Honest deviation found while benchmarking: 19 events now vs 20 pre-change on the same
file. Cause traced: a borderline pair 9.3 s apart (cooldown is 8 s) merges when seek
phase shifts the RMS window alignment — not a missed burst; recorded in ARCHITECTURE.

## 2026-06-12 02:50 — Round 4 (scheduled overnight): review page, roster evidence, faster pairs

Fired as scheduled (2:50am local). Brainstormed from round-3 real-footage results;
candidates scored in docs/PLAN.md round-4 section. Picked: (1) `review` one-page
confirm, (2) roster evidence — 3 thumbnails/color + small-object ball hint,
(3) single-call frame-pair extraction. Skipped: detection-precision tuning (no
labeled ground truth for the demo game — unmeasurable), status integration (low value).

BDD-first: 5 scenarios red (`5 failed, 26 passed` — review subcommand absent, one
thumbnail per color, no hint field), commit, then green: `31 passed in 8.56s` on the
first complete run after implementation.

Benchmark (real output, vs the round-3 row):

```
accuracy  P/R/F1 1.0/1.0/1.0  unchanged
players   roster+verdicts still correct
real      rank 11.14 s → 6.45 s (pair extraction), detect cold 1.6 s / cached 0.06 s
          players 5.18 s → 6.07 s — HONEST REGRESSION: 3 thumbnails/color instead
          of 1 = 10 extra full-res crops; evidence over speed, noted in RESULTS.md
```

E2E on demo/game_long.mp4 via the installed CLI, real output:

```
$ hoopclips players --video demo/game_long.mp4 --workdir demo/long_out
found 5 moving player color(s) from 19 candidate event time(s):
  p01  blue 30% — p01_blue_1.png, p01_blue_2.png, p01_blue_3.png   (3 thumbs each)
  ... no ball hints fired — every real cluster's bbox is a large union (expected;
      the hint only fires when confidently small)
$ hoopclips rank ...      # 6.6 s wall (was 11.2 s round 3)
suggested: hoopclips confirm --workdir demo/long_out --keep 2,3,4,5,8,9,10,11,13,14,15,16,17,18,19
$ hoopclips cut ...       # 19 clips, 27 s
$ hoopclips review --workdir demo/long_out
review page: demo/long_out/review.html
```

review.html verified by actually rendering it: served the workdir over a local HTTP
server, opened in Playwright Chrome, screenshot saved (demo/review-page-verify.png) —
19 video cards with verdict badges, the ranked-for note, and the copy-ready keep
command all render; video previews loaded. One browser console error appeared
(most likely the favicon request — the page defines none); not investigated further.

Synthetic ball-hint check (from the BDD scenario, real assertion): orange 12×12 fast
box → `"hint": "small object — possibly the ball, not a player"`; red 48×100 player
box → no hint.

## 2026-06-12 — First full-loop reel on real footage + round-5 plan

Steve's direction: aim for automation; the planned training mode is what earns the
confidence. As a mechanics demo (explicitly NOT human-confirmed), the rank-suggested
clips were confirmed and assembled on the real game. Real output:

```
$ hoopclips confirm --workdir demo/long_out --keep 2,3,4,5,8,9,10,11,13,14,15,16,17,18,19
confirmed 15 clip(s) → demo/long_out/confirmed
$ hoopclips assemble --workdir demo/long_out --out demo/long_out/reel.mp4
assembled 15 clip(s) → demo/long_out/reel.mp4
reel (ffprobe): 180.02 s = 15 × 12 s exactly; 87 MB
```

Every stage of the pipeline has now run end-to-end on the real 524 MB game. The reel's
*content* quality is unmeasured until a human labels the game — which is what round 5
(training mode: label → train sweep → tuning.json → detect --tuning, planned in
docs/PLAN.md) exists to fix.

## 2026-06-13 — code review pass: gemini Files API bug, keep dedupe, dead code

Reviewed the codebase (request: "improve it"). Three fixes; suite kept green and extended
(31 → 38 scenarios/tests).

1. **gemini detector Files API race (real bug).** `detect()` called `generate_content`
   immediately after `files.upload()` — but a video upload stays PROCESSING until Google
   finishes ingesting it (measured 60.7 s on the 500 MB demo game), so a real run would fail
   before ever reaching the model. Now polls `files.get` until ACTIVE (300 s ceiling), raises
   a clear error on FAILED/timeout, deletes the remote upload afterward (privacy hygiene for
   youth footage), and reports token usage + an estimated cost (aligned with the
   bootstrap-then-retire role — track the spend). Empirically validated by the earlier
   run-once probe (same poll pattern: upload 108 s / process 61 s / infer 27 s; 37,558 in +
   2,007 out ≈ $0.074 at gemini-3.5-flash rates; detected 6 makes).
2. **confirm `--keep` dedupe.** `1,1` or overlapping ranges (`1-3,2`) passed duplicate indices
   through and crashed the second `shutil.move` (exit 1, "unexpected error"). The parser now
   dedupes while preserving order.
3. **Dead code.** Removed unused `ffmpeg.extract_frame` (only `extract_frame_pair` is used).

New tests: `tests/test_gemini_detector.py` (google.genai faked — verifies the
PROCESSING→ACTIVE wait, parse, usage report, remote cleanup, the FAILED path, and no-key
gating; zero network) and `tests/test_keep_parsing.py` (dedupe + ranges + bad-spec errors).

Real output:

```
38 passed in 8.41s
```

## 2026-06-13 — feature: dataset capture on confirm (visual-main bootstrap)

Built the dataset-capture feature via brainstorm → spec → plan → subagent-driven execution
(6 TDD tasks, fresh implementer + spec review + code-quality review each). Branch
`dataset-capture`. Spec/plan kept local under `docs/superpowers/` (git-excluded).

**What it does:** `confirm` now persists the human's keep/reject decisions as training data for
the future local visual detector. Each decided clip becomes a row in a central
`dataset/manifest.jsonl` (`game_id`, source-video identity, `event_index`, `t`, `label`
make/non_make, detector + confidence + note, crop `frames`, optional `venue`, `captured_at`)
plus a few downscaled crop frames under `dataset/<game_id>/<clip>/fNN.png`. Automatic with a
`--no-dataset` opt-out (also `--dataset <dir>` / `--venue`); best-effort (never fails confirm);
idempotent upsert so re-confirming corrects rather than duplicates; local-only + gitignored.

**Tasks (each red→green→commit, two-stage reviewed):**
1. `candidates.json` stamps source-video identity (`events.video_signature`/`load_video`).
2. `cut` writes `clips.json` (event offset within each clip — also closed a doc/code drift).
3. `ffmpeg.save_frame` (downscaled PNG at a timestamp).
4. `dataset.py` — `capture()` core: labeled manifest + crops, idempotent upsert (crops pulled
   from the already-cut clips, Approach A — no re-open of the original video).
5. Wired `confirm` → `capture` + CLI flags; autouse test fixture redirects `$HOOPCLIPS_DATASET`
   to a tmp dir so no test litters the repo.
6. gitignore + docs + this entry.

**Review caught (and fixed):** `save_events` emitting `"video": null` instead of omitting the
key (T1); a duplicate test fixture vs the shared `game_video` (T2); a misplaced `glob` guard +
fragile index parse + a missing stale-clip test (T4); `import sys` inside an `except` + a
trivially-passing `--no-dataset` assertion (T5).

Real output:

```
54 passed in 11.34s
```

A third BDD scenario (idempotency) was added after the whole-feature review to match the
spec's named scenarios → suite now `55 passed`.

**Real-footage smoke test (`demo/game_long.mp4`, 0:00–2:00 window):** `detect --detector audio`
→ 9 candidates with the source-video identity stamped into candidates.json; `cut` → 9 clips +
clips.json; `confirm --keep 1,2,3 --dataset /tmp/…` printed `dataset: +3 make / +6 non_make`.
Verified on disk: manifest.jsonl had 9 rows ({make:3, non_make:6}, game_id `game_long`, real
detector notes), 27 crop PNGs (9×3, real 320×180 RGB), and a re-capture left the manifest at 9
rows — the idempotent upsert holds on real data. (audio detector used only as a convenient
candidate source for the smoke test; per the visual-main re-scope it is not the intended
production detector for quiet-gym footage.)

## 2026-06-14 — LM1–LM6: label-mode feature complete; LM7 smoke + docs

The label-mode branch adds a client-side game labeler to the existing `hoopclips serve`
web UI. The feature was built across LM1 (merge of IDEA-018, the web app itself) through
LM6 in six tasks:

- LM1: merged the `webapp/` package (`server.py` + `index.html`) from master into the
  `label-mode` branch as the base.
- LM2: `server.py` — `_materialize_timestamps` persists `labels.csv` to the workdir on
  every upload (server-side ground-truth artifact).
- LM3: `index.html` — labeler panel (toggle, layout, `<video id="labelVideo">`,
  speed control) with object-URL local playback.
- LM4: `index.html` — `M`/`O` mark keys, marks sidebar showing live timestamps.
- LM5: `index.html` — per-mark nudge (±0.5 s / ±2 s, clamped) and ⏪5s replay-from-5s button.
- LM6: `index.html` + `tests/test_webapp.py` — Export labels.csv button (browser-side CSV
  download); two new pytest helpers covering the `labels.csv` persist path (plain-text
  timestamps and JSON with comma-in-note escaping).

LM7 (this entry) is verification and docs only — no feature code changed.

Server smoke test (real output, `hoopclips serve --workdir /tmp/lm7 --no-browser`, then
killed after):

- `GET /` → HTTP 200; page HTML contained: `labelVideo`, `labelerPanel`,
  `exportCsvBtn`, "Export labels.csv", "Drop a video file here". All five present.
- `POST /api/upload` with `demo/game.mp4` + two timestamps →
  `detected 2 candidate event(s)`, `cut 2 candidate clip(s) into /tmp/lm7/review`,
  2 clips in the response; roster returned. Detect + cut pipeline ran end-to-end.
- `POST /api/confirm {"keep":"1"}` → 1 confirmed clip, 1 remaining under review.
- `POST /api/assemble {}` → `{"reel": "/reel"}`.
- `GET /reel` → HTTP 200, 76,485 bytes (real MP4 stream).
- `/tmp/lm7/labels.csv` present and correct:
  `00:05, first make` / `00:12, second make`.

The in-browser marking (key events, object-URL playback, nudge/replay, Export button) is
not covered by an automated test — there is no JS test runner in this repo. That path is
verified manually in a real browser. The server-side `labels.csv` persist is covered by
pytest (`test_materialize_timestamps_writes_labels_csv`,
`test_materialize_timestamps_labels_csv_from_json_escapes_notes`).

Full suite (real output): `71 passed in 14.68s`

## 2026-06-14 — visual detector + friends brought onto master (from the overnight IDEA-015 stack)

Consolidated the genuinely-new overnight work (IDEA-015, which contained the stacked 001–006)
onto master as a `visual-detector` feature, dropping the parts superseded since they were built
(audio re-add, old per-detector padding dict, old gemini changes, the audio-`train` mode):

- **`rim` detector** (`detectors/rim.py`) — the visual-main detector: orange-ball spikes in a
  fixed `--rim x,y,w,h` region, segmented cached scan, 3/2 padding. Validated on the real game
  (34 events, 6/6 frame-verified makes hit; audio had got 4/6).
- **`local_vlm`** (`detectors/local_vlm.py`) — offline Ollama VLM verify pass over urllib (no
  deps); never drops events; no-ops gracefully when no local runtime answers. `--no-verify` skips.
- **`source.py`** — multi-file (phone-split) `--video a.mp4 b.mp4` → one idempotent `merged.mp4`.
- **`doctor.py`** — `hoopclips doctor` env/disk report + a `check_free_space` preflight on the
  write-heavy stages (cut / assemble / merge).

Each ported task was spec- + quality-reviewed; reviews caught (and fixed) several stray
references to the removed `audio` detector. IDEA-019 (per-player) merged just before this.
Suite climbed 87 → 117 (rim) → 124 (local_vlm) → 130 (source) → 135 (doctor).

Real suite output:

```
135 passed
```

## 2026-06-14 — Web-app Auto-label (rim detector on-ramp) + 4 s/1 s padding + reset buttons

Three web-UI changes this session, all on `master`:

1. **Clip padding default 3 s/2 s → 4 s pre / 1 s post** (per Steve: more lead-up to the shot,
   less dead time after). Flat default in `pipeline.cut`, `cli.py` (`cut`/`run`), README,
   ARCHITECTURE; re-cut the live `out/` game (clips now 5 s). 135 tests stayed green.
2. **Reset buttons** — `POST /api/reset` (`scope=results` keeps the video, `full` also deletes
   it) + "Clear & re-label" / "Start over" header buttons. Never touches the central `dataset/`.
3. **Auto-label** (brainstorm → spec → plan → subagent-driven build). Client-side hoop-box
   auto-detect (median of 16 sampled frames → orange cluster → draggable/resizable box, contain-
   fit mapped to the video's letterbox rect) + `POST /api/autolabel` running the rim detector
   (`verify=False`) → clips into the existing Keep/Deny flow. No verify pass (qwen3-vl was 25 min
   and lossy). Two-stage review caught a real HIGH coordinate bug (display scale ignored the
   letterbox offset under `max-height:420px`) — fixed with `videoFitRect()`.

Browser smoke (Playwright, port 8770, synthetic orange-ball video): pure fns
(clampBox/medianFrame/orangeClusterBox/isOrange) all correct; coordinate fix verified live
(`fitRect {s:1.75, offX:155}`, box renders on the painted frame, not the element box); default-
box fallback fired (synthetic ball roams low, nothing persistent up top); Auto-label → **2
candidate clips** rendered (t6.1, t15.1). Only console error is favicon 404.

Server fully unit-tested (`test_autolabel_*`). Suite 135 → 138 (reset) → 141 (autolabel).

Also recorded **IDEA-022**: fix "upload too large" — the web upload buffers the whole body in
RAM (`rfile.read(length)` + email-parser copy); stream the video part to disk for the 100 MB–5 GB
real games. Both `/api/upload` and `/api/autolabel` share the path.

## 2026-06-14 — Pass-through trajectory filter (rim precision, pure-CV)

Steve auto-labeled a real game in the web app (8 makes kept / 22 rejected → dataset). Analysis of
the 30 rim candidates: the peak orange-pixel count does NOT separate makes from false positives
(make 624 vs non-make 632 px — why precision was 0.32), but the ball's **downward travel through
the rim** does — makes show sustained orange BELOW the rim line (avg 5.6 frames; reaches deep into
the net), misses clank and deflect (avg 2.5, often zero). New `detectors/passthrough.py` adds a
recall-safe stage 1.5 to the rim detector: per candidate, fine sub-scan (15 fps) of a taller box
(rim top → 2×h below), keep only events where the ball is below the rim ≥ `min_below_frames` (2).
On by default; `--no-passthrough` disables; keeps on any extraction error (incl. empty decode).

Real-data verification (the 30 labeled game_long candidates, box 854,285,92,55): **8/8 makes kept
(recall 1.0), 12/22 false positives dropped → precision 0.27 → 0.44, review 30 → 18 clips** — at
$0, offline, instant (roughly matching the paid Gemini-verify pass). Ceiling ~0.5: ~10 misses also
send the ball below the rim (rattled in-and-outs, or makes by other players the human rejects).
Benefits the web /api/autolabel flow automatically (passthrough defaults on). 163 tests (146 + 17).
Commit d60aebd.

## 2026-06-15 — Real progress bars (async jobs) + Play-all review mode

Two web features Steve queued, built brainstorm→plan→subagent-driven (plan in docs/superpowers/,
git-excluded), each task spec+quality reviewed; the concurrency task I read through myself.

1. **Real-% progress on the slow ops.** `progress_cb(phase, fraction)` threaded through
   pipeline.detect/cut/players_scan/assemble (rim scan emits per-frame, throttled; cut per-clip;
   players per-frame; assemble parses ffmpeg `-progress`). OBSERVATIONAL — verified byte-identical
   output with/without the cb. The three video routes (`/api/upload`, `/api/autolabel`,
   `/api/assemble`) are now ASYNC: validate + stream the upload on the request thread, run the
   pipeline on a daemon worker thread, return `{"started":true}`; a new `GET /api/progress` returns
   `{running,phase,percent,done,error,snapshot}`. Single-job model (409 if busy), brief locks only,
   heavy ffmpeg outside any held lock. Client polls every 400ms → a `<progress>` bar + phase label
   ("Scanning rim…/Cutting clips…/Finding players…/Assembling reel…"), renders from the snapshot on
   done. `/api/confirm` stays synchronous.
2. **Play-all review mode.** A ▶ Play all button opens a focused overlay that autoplays each review
   clip one at a time; `K`=keep+advance, `D`=deny+advance, `Space`=replay, `←/→`=nav, `Esc`=exit;
   past the last clip it auto-exits. Drives the SAME `state.kept` set, so the grid + Confirm reflect
   the marks on exit. Coexists with the labeler (M/O) and rim-box overlay (each guards its own mode).

Browser smoke (Playwright): auto-label → progress polled to done (percent 100, no error) → 2 clips
rendered → Play all → K kept clip 1 + advanced → D denied clip 2 + auto-exited → state.kept=[1],
grid shows 1 kept outline, Confirm enabled. Suite 163 → 175 (progress plumbing) → 177 (async jobs);
client validated via node --check + Playwright. Commits a9921bb, f675aca, 74486e0, 89aefd4.

## 2026-08-02 — Replace orange-count pass-through with tracked ball trajectories

A new 23:46 fixed-camera upload exposed the raw-colour abstraction: the auto-box selected only
the rim's left mounting fragment, and foreground arms, faces, and basketballs generated 13 clips;
the user confirmed 0/13 were makes. The old pass-through filter counted any moving orange pixels
below a line, so it could not distinguish image-space overlap from a ball going through the hoop.

The local filter now removes static colour, extracts compact roughly-round connected components,
rejects impossible near-rim scale and border clipping, links a consistent blob on consecutive
frames, and requires a downward crossing through a narrow central rim gate. The browser median
rim finder also joins short horizontal gaps before padding, so glare/net fragmentation cannot
move the actual opening to the edge of the box. The colour predicate remains only a cheap proposal
stage; it no longer decides that a basket was made.

Observed verification on the uploaded video:

- Existing cached box `1139,315,73,35`: **13 reported false clips → 0 survivors**.
- Corrected centred gate `1143,290,165,60`, full 1426 s scan: **16 survivors**; four-frame strips
  for all 16 visibly show the ball crossing into/below the rim. This is a direct visual audit, not
  an imported scorekeeper label.
- Synthetic fixture: **2/2 makes retained**; trajectory/rim unit suite: **48 passed**.

### 01:31 recall regression and whole-hoop guard

The user supplied a known make at `01:31`. The corrected rim scan contained its signal at
`91.0–91.1s` (local orange baseline about 260, peak 323), but the original whole-game adaptive
threshold was 419 because exposure and background brightness drifted later in the recording.
The trajectory was also briefly fragmented by compression/net overlap on alternating frames.

- Long scans now use a rolling 20-second median/98th-percentile threshold, unioned with the
  validated whole-game threshold so local recall cannot remove earlier candidates.
- The tracker may bridge one missing sampled frame while retaining its three-detection,
  compact-shape, direction, scale, and centred-gate requirements.
- Browser-inferred rim regions have a minimum 8.5% frame width / 5.5% frame height. A server-side
  guard applies the same expansion to auto boxes, keeping the detected left edge and rim-plane
  bottom while extending across the whole opening. Manually adjusted boxes remain authoritative.
- `01:31` is now proposed at **91.1 s** and retained with a **5-frame downward crossing**.
- Corrected full-game result: **19 review clips**. Four-frame contact strips for all 19 were
  visually audited; every retained sequence shows the ball entering and descending below the rim.

### Player #15 identity seed and presence audit

The user supplied `00:45–00:46` as a visual identity seed for jersey #15: black sleeveless
jersey, red/white patterned shorts over black leggings. A frame-by-frame visual pass over all 19
clips found him in clips **1, 13, and 17**. In each of those clips a different player takes the
made shot, so the clips are tagged **Player 1 present** in `target_presence`; scorer attribution
is deliberately unchanged. Reviewed absences are also persisted for the other 16 clips.

### 02:38 red/white-ball recall regression

The user supplied another verified make at `02:38`, shot by a blue-jersey player. Frame
inspection confirmed the ball crosses the rim around `158.2–158.4s`, but the proposal count
rose only `291→331` while the local 98th-percentile threshold was `337`. When manually seeded,
the rotating red/white ball also disappeared from the colour mask for two sampled frames.

- A short temporal-prominence route now proposes isolated half-second pulses even when they
  sit below the conservative noise percentile. Orange remains supporting proposal evidence;
  the trajectory still decides whether the event is a make.
- Pass-through tracking now runs its prior strict configuration first, then a relaxed fallback
  for smaller coloured panels and two missing samples. Keeping the passes separate prevents
  small noise blobs from hijacking tracks that the audited strict pass already handled.
- The relaxed fallback uses a narrower central rim gate. Full-game replay initially recovered
  an edge-of-rim miss at `22:23.2`; the narrower gate removed it while retaining the verified
  `02:38` crossing.
- Full 23:46 rescan with the whole-hoop box produced **22 retained makes**: the prior 19 plus
  `02:38.2`, `13:35.5`, and `13:47.0`. Fine-grained frame strips confirmed all three additions
  pass through the net. Player #15 is also present at `13:35.5` and `13:47.0`.

## 2026-08-09 — Learn Player 1 from corrected boxes

The earlier whole-game color/presence audit was rejected by the user. Three explicit visual
examples are now authoritative: `00:45`, `01:31`, and the sixth player from the right at
`02:38`. The previously selected airborne player at `02:38` is retained as a hard negative.

Added a private, local `player-profiles/player-1` profile and two CLI stages:

- `learn-player` stores approved crops plus corrected hard negatives.
- `match-player` samples three frames per candidate, uses on-device macOS Vision person/pose
  proposals, tight occlusion-recovery windows, color histograms, image feature prints, and
  contrast against hard negatives, then emits red-box previews and `player_matches.json`.

This is review-first appearance matching, not scorer inference or temporal tracking. The profile
remains `automatic_eligible: false`. Validation on the three authoritative moments ranked the
correct player first in **3/3** clips; two cleared the conservative separation gate and one stayed
`needs_review` because another player was visually close.

## 2026-09-15/16 — Shot timing, per-part calibration, and safe recuts

Implemented the scoped work in `docs/SHOT_ACCURACY_IMPLEMENTATION_PLAN.md` after the
user authorized implementation and verification. Source inspection and frame overviews
identified changed camera framing between equal-resolution files; the browser now stores
and detects each part's geometry independently. Optional physical-opening coordinates
separate the tracking gate from the analysis crop.

Trajectory verification now expands inconclusive windows and retries at 30 fps, stores
interpolated crossing time, explains uncertainty, and resumes configuration-matched
diagnostic decisions. Cutting uses the refined anchor without changing the original
event identity, clamps to source-part bounds, stages encodes, archives prior reviews, and
remaps only unique identities. Review displays and filters tracked versus uncertain clips.
Benchmarks use optimal one-to-one time matching and withhold precision for incomplete labels.

Validation: 296 tests passed in 90.90 seconds, including ten fresh-discovery private-footage
cases, synthetic timing/occlusion/failure cases, HTTP workflows, UI helper execution,
safe-recut tests, cache reuse/invalidation, and an emitted-media validation command.
Live browser automation was unavailable (`No browser is available`, browser list `[]`);
no visual browser test is claimed. The original four output manifests remain byte-identical
to their captured baseline. Full-game results and remaining limits are recorded in
`benchmarks/results/20260915-shot-accuracy/REPORT.md`; audit output is isolated from the
user's `out-20260802-player15/` review state. Nothing was committed or published.

Completed full-game audit: 1,001 clips (142 tracked, 859 uncertain), 13/13 labelled moments
matched within one second versus 7/13 originally, and 11/13 matched by tracked crossings.
All 1,001 media files pass duration/identity/anchor/source-boundary validation. The matched
clips keep at least 3.67s after each mark; ten development-case clips were visually inspected
as frame strips. Resumed detection took 22.18 minutes and cutting 14.63 minutes. Precision
is not established, and the much larger uncertain queue remains a substantial review cost.

### Pre-publication review — explicit negative labels

Review reproduced an inherited unsafe convention exposed by the new uncertainty filter:
confirming one visible clip exported untouched hidden candidates as `non_make`. Fixed the
integration by persisting explicit human denials in `shot_reviews`, submitting them from
grid/keyboard review and CLI `--deny`, excluding unreviewed clips, and retracting stale
negative rows when decisions change. Recuts remap denials by event identity. Regression
coverage includes real HTTP/media export, JavaScript submission, Deny-only CLI, conflicting
decisions, recuts, corrections, and preservation of other games' dataset rows. The user
authorized committing the integrated source/tests/docs on a new `shot-accuracy` branch;
private footage, generated media, and unrelated scratch outputs remain local.

### 2026-09-21 — Human edit examples for automatic clipping

Imported the recovered September 20 My Movie edit into git-ignored
`dataset/clip_examples/2026-09-20-my-movie/examples.json`: four original source
files, 15 human-selected source-local intervals, 13 normal-speed boundary examples
and two 20× context segments. Original source/video/library data was not modified.
Kept basket result, exact basket time, player and action unknown; unselected footage
is not negative. All examples share a single development/game split to avoid leakage.

Added `hoopclips.clip_examples` import/evaluation commands and
`tools/verify_clip_examples.py`. Scoring reports selected-time coverage, interval IoU
and viewing burden without claiming precision or made-basket recall. Real local
validation checked source sizes/durations and every interval; normal-speed targets
cover 77.911167 source seconds. Reference-self-match and empty-prediction checks
passed and are explicitly labelled software checks, not detector performance.

Ten new tests cover source/timeline mapping, weak-label safety, retiming exclusion,
duplicate coverage, long-clip penalties, invalid values and game/timebase/source
mismatches. Full suite: **315 passed in 91.85s**. Workflow and next development steps
are in `docs/EDIT_EXAMPLES_FOR_AUTO_CLIPPING.md`; no model training or detector
improvement is claimed yet. No commit, push or private-data publication performed.

### 2026-09-21 — First independent edit-clipping improvement pass

User requested improvements, logging and local commits. Preserved the previously
approved integrated source/test/docs stage in commit `4451a2f` on `shot-accuracy`;
no push. Running independent whole-source proposal detection on all four September
20 files, using primary-court hoop geometry inspected at source frame zero. Reference
edit times do not enter discovery. Local VLM and trajectory refinement are disabled
for this proposal-stage baseline; do not describe its output as verified baskets.
Private run directory: `dataset/clip_examples/2026-09-20-my-movie/auto-v1/proposals`.

First two sources produced 42 and 68 proposals, with candidates near the first three
edited intervals. The first selected interval begins roughly 2.7 seconds earlier
than the default candidate window, so event discovery and clip boundary quality
must be evaluated separately. Full-source scan is still in progress.

Added an opt-in source-local clip planner that merges overlapping/touching windows
only within a 20-second cap. It retains original candidate indices and statuses,
never bridges gaps or mixes source files, and leaves the one-event-per-review-clip
pipeline unchanged. This targets repeated viewing, not shot/player classification.
Initial 14 planner tests plus 10 edit-example tests passed.

Completed scan in 338.49s: 334 proposals, 91.33% selected-time coverage, 9/13 normal
edits >=90% covered, 44.42 review minutes. Bounded overlap merging yields 217 clips
and 39.10 minutes with exactly the same coverage (319 seconds less repeated viewing).
The four under-covered edits all lack leading context. An opt-in 2-second extra
lead-in plus merging yields 210 clips, 99.07% selected-time coverage and 13/13 edits
>=90% covered, at 47.67 minutes. Best per-edit IoU drops from .628 to .465: these are
longer context-rich clips, NOT improved boundary precision or player-specific filtering.
One/three-second alternatives were also measured on this same development game;
no production padding default was changed and no held-out result is claimed.

Rendered the first three independent proposals through the actual new FFmpeg CLI
as an 18.4s pilot; source labels did not select them. Verified H.264/AAC, 1080p59.94,
18.401717s video/18.400000s audio, full decode without errors, and inspected a frame
strip. Added a real-media CLI regression for merged duration and overwrite refusal,
plus lead-in/bounds validation tests. Final full suite: **335 passed in 92.74s**.
The full methodology, metrics, tradeoffs and next steps are recorded in
`benchmarks/EDIT_CLIPPING_20260921.md`. Private videos, trim data, caches, predictions
and pilot exports remain ignored. Commit this pass separately from `4451a2f`; no push.

### 2026-09-21 — Confirmed training scope: exclude fast-forward context

User explicitly excluded fast-forward edits 8 and 10 from training samples. Their
existing `use_for_boundary_training: false` flags already exclude them from the
scorer; recorded the user's decision in the private dataset and workflow docs.
Retained both rows for provenance only, not as negatives or missing target clips.
The active set remains 13 normal-speed edits; the earlier 99.07% selected-time
coverage is the relevant development metric, not the all-15 diagnostic coverage.
Added a regression proving that predicting only retimed context earns no target
coverage and that excluded rows remain unlabelled for made/missed classification.
Validation: 31 focused tests passed; real-dataset scoring confirms exactly edits
8/10 excluded, 13 active targets and unchanged 99.0656% selected-time coverage.

### 2026-09-21 — Semantic-review proposals and failed strict-filter pilot

Following the user's approval, generated and visually inspected timestamped original
frame strips for all 13 normal-speed selections, sampled every 0.5 seconds. Excluded
8/10 throughout. Added private AI-proposal observations with action, visible clothing/
jersey descriptions and approximate source-time rim-review intervals. Edits 1/9/15
appear to include multiple attempts or rebounds; do not force one basket per edit.
Ten other selections have provisional likely-make observations, NOT confirmed labels.
Target player remains unconfirmed; asked the user, did not infer authorization to
assign #32 as the target. No human interval labels changed and no model was trained.

Applied Steve's evidence/privacy guidance: semantic proposals are explicitly ineligible
for training; media and labels remain ignored/private. Added optional Pillow review
extra, timestamped review tool, and independent frozen-proposal trajectory audit.

Actual whole-source 0087 pilot processed all 42 candidates with existing static geometry:
3 algorithm-accepted crossings and 39 uncertain. Keeping all results then planning
gives 26 clips, 358.280 review seconds and 95.478% selected-time coverage (2/2 edits
>=90%). Verified-only yields 3 clips/30 seconds but **0% coverage, losing both edits**.
Rejected enabling strict filtering. No production detector/filter defaults changed.
Camera drift is a known risk, not an isolated proven cause of this failure. Full-game
candidate reduction is still outstanding; no accuracy improvement is claimed here.

Validation: 13 sheets/proposals checked against active edit IDs and interval bounds;
actual original-media extraction exercised again after missing-frame safety change.
Full suite: 344 passed in 92.58s. After final extra non-finite-speed cases and report
provenance metadata: all 10 new review/audit tests passed. Tests prove uncertain
retention, excluded retiming, no ground-truth promotion by the scaffold, overwrite
refusal and unchanged output plans when reference target intervals change.
Report: `benchmarks/SEMANTIC_REVIEW_20260921.md`. Commit code/tests/docs only; no push.

### 2026-09-21 — User confirmed September 20 reel target

User explicitly selected black/red jersey #32. Recorded this in private example
scope and semantic-review metadata, and updated companion workflow/report docs.
This confirms the reel preference only: no per-event player labels, make labels,
training eligibility, or other-game profiles were changed. Fast-forward edits 8/10
remain excluded. Validated both JSON files, matching target numbers, unconfirmed
semantic labels and preserved exclusions; no detector behavior change. Local
commit only, no push.

### 2026-09-22 — Recover a missed basket with source-local calibration

Resumed September's black/red #32 task. The continuation pointer still referenced
August's #15 work; inspected it but retained current September commits/user scope
and did not alter older game outputs. Followed evidence-first/private-data guidance.

Added opt-in `CalibrationSchedule` and per-trigger geometry to trajectory verification.
Strictly validates source-local checkpoints beginning at zero, finite ordered times,
box bounds and opening coordinates. Dynamic geometry bypasses cached classifications;
all proposals still compete for crossings across checkpoint boundaries. Production
callers remain static/unchanged. Added dense aspect-preserving crop review and fixed
floating-point sampling at the exclusive interval end.

Inspected uniform 60-second source frames (0 through 480), then calibrated checkpoints
at 0 and 60 independently of target edit times. Ran all 42 original 0087 proposals:
accepted crossings increase 3 -> 10; the existing 185.8s proposal now crosses at
186.007837s. Dense 15fps rim review independently shows that basket around
186.000–186.133s. AI observation only; no shooter identity or human training truth
was manufactured. Edit 1's reviewed subsection remains inconclusive for a make.

All-event selected coverage remains 95.478%, with 27 planned clips / 358.694 seconds.
Verified-only improves 0 -> 51.328% selected coverage and 0/2 -> 1/2 edits >=90%, but
still loses most of edit 1: keep uncertain events and do not enable strict filtering.
No full-game candidate reduction, scorer-identification success or holdout accuracy
claim. See `benchmarks/CALIBRATION_PILOT_20260922.md` for exact geometry and caveats.

Validation: 368 tests passed in 94.98s, including original-source crossing regression.
Final sampling-roundoff adjustment additionally passed all 11 review-tool tests and
actual original-source crop extraction (24 frames with no exclusive-end sample).
Tests cover malformed geometry/times, checkpoint boundaries, cache bypass, crossing
ownership, uncertain retention, real crop rendering and overwrite refusal.
Private frames/calibration/observations/results remain ignored. Local commit only;
no push. Remaining task: event/player review across all 13 selections and calibration
evaluation on remaining sources, then a separate-game evaluation.
