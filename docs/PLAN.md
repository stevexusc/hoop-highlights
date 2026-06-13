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

## Long-term vision (revised 2026-06-13 — visual-main)

*Supersedes the implicit "tune the audio detector" direction of the original Round 5.
Decided with Steve across the 2026-06-13 session.*

> **Update 2026-06-13 (IDEA-016):** the audio detector has since been **removed entirely**, not
> merely demoted — wherever this doc says "audio demoted / secondary cue / `train` diagnostic,"
> read "audio removed." The local replacement is the visual detector.

**North star:** a fully local, zero-cost, zero-upload detector that finds made baskets on
fixed-camera gym footage about as accurately as Gemini does — so the recurring pipeline never
leaves the user's machine, and Gemini is needed only to bootstrap it.

**Why visual, not audio.** The `audio` detector's entire premise is crowd noise marking the
moment. The target footage is quiet rec/youth gym games with few spectators — there is no
reliable loudness signal, and no threshold tuning recovers a signal that isn't there. Worse,
audio fails on *recall*, and recall failure is unrecoverable in this pipeline: the
human-confirm step can reject a bad clip but cannot confirm a make that was never detected and
never cut. So audio is demoted to an optional secondary cue (a ±-few-seconds coincidence
re-ranker), never the primary detector for this venue.

**The signal lives in the picture.** On fixed-camera footage the make signal is visual: the
ball passing through a static rim region + net motion (rim-ROI CV), or — when a scoreboard is
on camera — a score increment (scoreboard OCR), which gives near-perfect timing for free.
These were "extension points"; they are now the **primary local target**. Research backs it: a
make/miss clip classifier on real footage reaches ~90 %+ (Basketball-51 / ACA-Net). The
realistic local end-state is that **small clip classifier**, not a heavy local multimodal LLM.

**Gemini's role: bootstrap, then retire.** Don't run Gemini on every game (upload + tokens +
privacy exposure every time). Run it on a *few* games to draft candidate timestamps; the human
corrects them in the labeling page into ground truth. That accumulates a labeled dataset over a
handful of games, which trains the local visual detector. Once local matches Gemini, Gemini
drops out of the routine path.

**Prove it before claiming it — against ground truth, not against Gemini.** Gemini is *not*
ground truth (its own recall on amateur footage is unverified). Comparing local-vs-Gemini
agreement only proves local learned Gemini's mistakes. So score BOTH Gemini and the local
detector against the human-confirmed labels (P / R / F1, with a temporal-match tolerance), on
held-out games not used for tuning. Pre-register the bar (e.g. local recall within N points of
Gemini's, both vs truth). The claim is then defensible: *"local matches Gemini's F1 against
ground truth at \$0/game and zero upload"* — equal accuracy **plus** free **plus** private.

**Training data is a byproduct we must capture.** The human-confirm step already produces
labels for free — every candidate is kept (a real make) or discarded. Today the workdir is
transient and that signal is thrown away. The data-collection phase must persist, per game: the
candidate clip/frames + its kept/discarded label (the truth) + Gemini's prediction (to measure
Gemini) + a venue/game id. **Train on the human labels, never on Gemini's output** — the latter
just distills Gemini's errors into a smaller model.

**Privacy escalates with retention.** A one-off reel is transient; a retained multi-game
dataset of youth footage is a real data-governance commitment (storage, consent, retention).
Decide this deliberately before accumulating, not after.

### Sequence

1. **Bootstrap** — run Gemini on a few games → human-correct into ground-truth labels (the
   labeling page, below).
2. **Capture** — persist labeled clips + predictions + venue id as a growing dataset.
3. **Measure** — benchmark Gemini and the current local detector against the labels on held-out
   games; this immediately quantifies Gemini's real recall *and* audio's quiet-gym failure.
4. **Build the visual detector** — scoreboard-OCR first if the score is on camera (cheapest,
   near-perfect timing); else rim-ROI CV + a make/miss clip classifier.
5. **Claim + retire Gemini** when local's truth-measured F1 catches Gemini's at \$0 and no upload.

## Round 5 — label a game + ground-truth benchmark (re-scoped 2026-06-13; not started)

> **Re-scoped 2026-06-13.** Originally "label a game → tune the audio detector." Per the
> long-term vision above, the local target is now **visual**, not audio. What survives
> unchanged: the `label` page (ground-truth labels are needed for *every* detector) and
> benchmark integration. What changes: the detector this data trains toward is the visual one
> (scoreboard-OCR / rim-ROI CV + a make/miss clip classifier), and the audio `train` sweep is
> demoted to a **diagnostic** — its job is now to *prove* audio's quiet-gym recall is poor (a
> valid, expected negative), not to deliver automation.

The immediate blocking unknown is unchanged: no game has ground-truth labels, so neither
Gemini's recall nor any local detector's accuracy is measurable. Labeling one game closes that —
and per the dual-use insight below, the same pass also yields the definitive reel for that game.

What the audio `train` sweep means, honestly: parameter fitting (threshold, cooldown) against
your labels — no ML, no model files, nothing learned beyond two numbers. A tuned profile
captures one gym's acoustics, and for a quiet gym the honest outcome is "this doesn't work
here" — which is exactly the diagnostic we want before investing in the visual detector.

### The dual-use labels insight

Labels are written in exactly the format the manual detector already reads (CSV,
time + note). One labeling pass therefore yields, immediately and with zero extra work:
the definitive reel for that game (run detect with the manual detector on the labels),
and the truth set that makes every future automatic run measurable.

### 1. `hoopclips label` — the labeling page

Generates `<workdir>/label.html` (same stdlib-html + vanilla-JS, no-server approach as
review.html): the full game in one video element with playback-speed controls, and a
single keyboard-driven loop — press one key when a basket goes in (a second key marks
opponent makes, recorded in the note column for later filtering). Each press drops a
timestamped row into an editable sidebar list: delete, nudge a mark by ±0.5/2 s, and a
"replay the 5 s before this mark" button to verify without losing your place. Export is
a download button producing labels.csv (Blob + download attribute works from file://),
with a copy-to-clipboard textarea as fallback. Watching at 2× makes a 50-minute game a
~25-minute labeling session — that is the honest floor; complete ground truth requires
watching everything once.

### 2. `hoopclips train` — sweep, score, recommend

Inputs: the video, the workdir, and `--labels labels.csv`. The loudness timeline is
already cached per video (round 3), and peak analysis is pure post-processing — so a
sweep over the full grid (threshold 4–16 dB, cooldown 4–12 s, ~60 combos) costs seconds,
not rescans. Each combo is scored against the labels with a ±4 s matching tolerance
(cheers lag the make; tolerance flag for unusual footage).

Objective: recall-weighted F2 by default, not F1 — in this product false positives are
cheap (the confirm step eats them) while a missed make is the worst failure. Report the
top combos as a table (P / R / F2 / events), the default-settings row for comparison,
and a plain-language verdict. If even the best combo has poor recall, say so explicitly
and recommend the manual path for this venue — a truthful "audio does not work in this
gym" is a valid and valuable training outcome. Per the 2026-06-13 re-scope this negative is
the *expected* result for quiet-gym footage; the path to automation there is the visual
detector, not a tuned audio threshold. `train` stays only as the diagnostic that proves it.

Output: `<workdir>/tuning.json` — recommended threshold + cooldown, plus provenance
(video identity, labels file, scores, git SHA, date).

### 3. `hoopclips detect --tuning <tuning.json>`

Explicit opt-in flag (no magic auto-discovery): detect loads the tuned threshold and
cooldown and reports that it is using them. Tuned profiles are plain files — copy one
between workdirs for games at the same venue.

### 4. Benchmark integration — measure every detector against ground truth

When `demo/game_long.labels.csv` exists, benchmarks/run.py gains a real-accuracy suite that
scores **every** detector against the human labels (not against each other): P / R / F1 (and
recall-weighted F2) with a temporal-match tolerance, plus a **cost column** (\$/game and upload
bytes — Gemini is non-zero, local is zero). Both Gemini and the local detector are scored on the
**same labels**, on held-out games not used for any tuning. This is the scorecard that decides
when local catches Gemini (see the long-term vision). Requires Steve to label the demo game once
(~7 minutes of watching); the agent cannot honestly produce these labels.

### BDD scenarios (red first, as always)

- label: generates a page referencing the video and the keyboard instructions; fails
  with exit 2 and a clear message when the video is missing.
- train: on a synthetic video whose bursts are quieter than the default threshold
  (+8 dB over median vs the 12 dB default), train recommends a lower threshold and the
  tuned settings score strictly better F2 than the defaults; writes tuning.json.
- train without a labels file: exit 2, message mentions label.
- detect with --tuning: finds the quiet bursts the default settings miss (candidate
  count asserted); output mentions the tuning file.
- train on labels nothing can match (e.g. silent video): verdict recommends the manual
  path; exit 0 — an honest negative is a successful run.

### Out of scope (deliberate)

- Any ML, embeddings, or per-player labels — the roster/rank hint path is unchanged.
- Automatic opponent-make filtering at cut time (the note column carries team; filtering
  is a later, separate decision).
- Multi-game label aggregation and cross-venue profiles — revisit after two real games
  are labeled.
- Multi-segment (phone-split) input — separate gap, separate round.

Effort: one round. The only human dependency: labeling the demo game unlocks the
real-accuracy benchmark; labeling one full game at the target gym unlocks trustworthy
automation there.
