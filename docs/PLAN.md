# PLAN — hoopclips: basketball player highlight generator (demo)

*Created 2026-06-11 03:41 by Claude Code (scheduled overnight build). Based on the research
report at `claude_knowledge/investigation/basketball-highlight-generation/REPORT.md` (2026-06-10).*

## Problem

Given a full-game basketball MP4 and a target player, produce a highlight reel of every
basket that player makes.

## Research conclusions this plan honors

1. **Full-auto "who scored" attribution does not exist** (OSS shooter attribution SOTA ≈ 4.6%
   success; every commercial product keeps a human or stat-feed in the loop). The proven
   shape is: **AI detects candidate made-basket events → a human confirms which clips show
   the target player**. A rec game has ~25–40 makes, so confirmation costs minutes.
2. Detection signals vary by footage type (rim-ROI CV for fixed cameras, Gemini for anything,
   scorebug OCR for livestream recordings) → detection must be a **pluggable interface**.
3. Clip mechanics: ffmpeg **re-encode cuts** (`-ss` before `-i`, libx264) for frame accuracy,
   then **concat demuxer** for lossless joining; pad pre/post around the event timestamp.
4. Privacy: never upload youth footage on a free LLM tier (free tier trains on uploads).

## Scope — buildable overnight

A Python CLI `hoopclips` with five stages:

```
ingest mp4 → detect (pluggable) → cut padded clips into review/ → human confirm → assemble reel
```

### Detectors (plugin interface)

| Detector | Status | Notes |
|---|---|---|
| `manual` | build tonight | Reads timestamps from CSV or JSON. Always works, no ML deps. This is also the "scorekeeper sync" integration point (research: Glory League model). |
| `stub` | build tonight | Deterministic events for tests. |
| `gemini` | build tonight (gated) | Implemented behind the interface; only runs live if `GEMINI_API_KEY` is set; clear error otherwise. Carries the privacy caveat. Not exercised by the test suite. |
| `rim-roi` (YOLO CV) | **extension point only** | Documented in ARCHITECTURE.md; not built overnight (needs model fine-tuning + real footage). |
| `scorebug-ocr` | **extension point only** | ScoreSight + change-detection wrapper; documented only. |

### Out of scope (deliberate)

- YOLO training / any ML inference tonight
- GUI for the confirm step (file-move convention + `confirm` subcommand instead)
- Reel polish (music, transitions) — ffmpeg recipes exist in the research; documented as future work

## Milestones

1. **M1 — Plan + scaffold**: docs, git init, venv, deps. *(commit: plan)*
2. **M2 — BDD red**: `.feature` files + step definitions that fail. *(commit: features red)*
3. **M3 — Core green**: events model, detector registry (manual/stub), ffmpeg helpers, pipeline detect+cut. *(commit per feature green)*
4. **M4 — Confirm + assemble green**: confirm subcommand, concat assembly. *(commit)*
5. **M5 — Failure paths green + gemini detector (gated)**: clear errors for missing ffmpeg/video/empty events/unknown detector/missing API key. *(commit)*
6. **M6 — E2E demo + docs sync**: run the CLI end-to-end on a synthetic video, paste real output into WORKLOG, reconcile docs. *(commit: final)*

## Success criteria (from the task brief)

- All BDD scenarios pass locally; real pytest output recorded in WORKLOG.md.
- CLI demonstrable end-to-end on synthetic video via the `manual` detector.
- README + ARCHITECTURE accurate to what was built; deviations from this plan noted in WORKLOG.
- Clean local git history; **no remote**.

## Test strategy (BDD)

- pytest + pytest-bdd; features describe observable CLI behavior, not internals.
- Synthetic fixture videos generated with ffmpeg (testsrc + sine audio, ~12 s) — no real footage.
- Scenarios that don't need ffmpeg (input validation, detector registry, gemini gating) run even
  if ffmpeg is absent; ffmpeg-dependent scenarios skip with a clear reason when it's missing.

## Round 3 — large videos, player pick, benchmark (2026-06-11)

User goals: (1) real games are 100 MB – 5 GB files — design how the pipeline accesses
them; (2) identify players in the video and let the user pick whose highlights to
produce; (3) verify on the real `demo/game_long.mp4`; (4) a benchmark so improvement
is measurable; (5) keep the existing architecture and patterns.

### 1. Large-video access — never decode more than needed

Measured on `game_long.mp4` (500 MB, 1080p30, 6.9 min) before any change: the audio
detector decoded the **video** stream it never looks at — 11.55 s wall / 79.7 s CPU.
Audio-only decode of the same file: 1.40 s wall / 2.2 s CPU. The plan:

- Audio detector decodes audio only (`-vn`, explicit `-map 0:a:0`).
- **Segmented scanning**: the loudness timeline is scanned in `--segment-seconds`
  windows (default 600) via ffmpeg input seeking; each segment's scan is cached in
  `<workdir>/cache/audio_scan.json`, keyed by video size+mtime — an interrupted or
  re-run detect reuses finished segments (resume). Peak analysis runs once over the
  merged timeline, so the median threshold stays global and segment boundaries add
  no artifacts.
- **Window access**: `detect --start/--end` (timecodes ok) confine work to any slice
  of a long video; manual detector filters to the window, audio detector seeks to it.
- Cut already input-seeks (`-ss` before `-i`); no stage ever loads the whole file.

### 2. Player roster → pick → rank (research-honest attribution)

Automatic "who scored" attribution remains unsolved (research SOTA ≈ 4.6%) — so the
machine does what it *can* do reliably on fixed-camera footage and stays a hint:

- `hoopclips players`: sample frame pairs across the video (at candidate times when
  candidates.json exists), find **moving regions** by frame differencing (pure
  stdlib on small ffmpeg-extracted PPM frames), cluster their dominant clothing
  colors → a roster of distinct moving colors with cropped **thumbnail evidence**
  under `<workdir>/players/`. Filesystem is the UI, as with review/.
- `hoopclips pick --player p01|red [--name Ava]`: record the selection in players.json.
- `hoopclips rank`: for each candidate event, sample frames around it and score the
  picked color's share of moving-region area → ranking.json with
  likely/unsure/unlikely verdicts and a suggested `confirm --keep` line. The human
  confirm step remains the precision filter; rank only orders the review.
- Honest limits (documented): a color roster merges same-colored players; rank is a
  presence hint, not attribution. Gemini-based roster/verify stays an extension point.

### 3. Benchmark — `benchmarks/run.py`

Stdlib-only script: synthetic accuracy benchmark (burst video with known event times
→ precision/recall/F1 + wall time), synthetic players benchmark (two moving colored
boxes → roster found, rank verdicts correct), and real-video benchmark (detect cold /
detect cached / players / rank / cut timings + counts on `demo/game_long.mp4`).
Results append to `benchmarks/RESULTS.md` and `benchmarks/results/*.json` with git
SHA, so any future change is comparable. The pre-change hand-timed baseline is the
first row.

### Out of scope (deliberate, unchanged rationale)

- ML/Gemini player identification (privacy + the research finding; extension point).
- Jersey-number OCR; individual separation of same-colored players.
- GUI — roster thumbnails + CLI pick keep the filesystem-as-UI convention.

## Round 4 — review page, roster evidence, faster sampling (2026-06-12)

Overnight round (scheduled): brainstorm improvements from the round-3 real-footage
results, pick the top candidates, work them BDD-first.

### Candidates considered (value vs effort)

| candidate | value | effort | verdict |
|---|---|---|---|
| One-page review.html for the confirm step | high — confirm IS the product's human step; 19 clips in QuickLook is the slowest part of the loop | low-med | **picked** |
| Roster evidence: multiple thumbnails + ball hint | high — real roster had 5 colors incl. ball/shadow artifacts and one thumbnail each; picking wrong wastes the whole rank | low | **picked** |
| Frame-pair extraction in one ffmpeg call | med — players 5.18 s / rank 11.14 s are dominated by per-frame ffmpeg invocations; benchmark-measurable | low | **picked** |
| Audio detection precision tuning on real footage | ? — no ground truth for the demo game; unmeasurable | med | skip (needs a labeled game first) |
| status awareness of players/rank/review | low | low | skip — fold in later |
| Rim-ROI / scorebug-OCR / ML roster | — | — | out of scope (no ML deps; extension points stand) |
| Reel polish (music, transitions) | — | — | deliberate non-goal from the research |

### 1. `hoopclips review` — the confirm step on one page

Generates `<workdir>/review.html` (stdlib `html` only, relative paths): every clip in
`review/` as an inline `<video>` with its index and event time, the rank verdict badge +
score per clip when `ranking.json` exists, the suggested `confirm --keep` line ready to
copy, and a section for already-confirmed clips. Filesystem stays the UI — the page is
just a faster lens over `review/`. Errors with exit 2 ("run cut first") when no clips.

### 2. Roster evidence quality

- Up to 3 thumbnails per roster color, from the 3 highest-motion sample times
  (`players/p01_blue_1.png` …) — one frame was not enough to tell jersey from
  ball/shadow on real footage.
- Honest small-object hint: when every sample's moving-pixel bbox for a color has a
  smallest dimension under 15 % of the frame height, mark the roster entry
  `"hint": "small object — possibly the ball, not a player"` and print it. Big unions
  (multiple same-colored players) stay unhinted; only confidently-small clusters get it.

### 3. Pair extraction — one ffmpeg call per frame pair

`extract_frame_pair()` decodes both frames of a differencing pair in a single ffmpeg
invocation (`fps=1/gap`, two PPMs on one pipe) instead of two seeks. Expected ~2× on
players/rank wall time; proven by `benchmarks/run.py` against the round-3 row. No
behavior change — existing scenarios stay the spec; the benchmark is the measure.
