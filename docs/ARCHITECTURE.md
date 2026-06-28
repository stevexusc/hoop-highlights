# ARCHITECTURE — hoopclips

*2026-06-11. Rationale citations refer to `claude_knowledge/investigation/basketball-highlight-generation/REPORT.md`.*

## Design center

The research's core finding: detection of made baskets is cheap and automatable; **attribution
to a named player is not** (no working OSS, vendors all use humans/stat feeds). So the
architecture optimizes the human-confirm loop instead of pretending to solve attribution:
the machine over-generates candidates (high recall), the human filters (perfect precision,
minutes of effort).

## Module layout

```
src/hoopclips/
├── __init__.py          # version
├── cli.py               # argparse CLI: detect | cut | confirm | assemble | status | players | pick | rank | associate | review | run | serve
├── events.py            # CandidateEvent dataclass + candidates.json (de)serialization
├── pipeline.py          # stage orchestration + workdir layout
├── ffmpeg.py            # ffmpeg/ffprobe discovery, probe, frame extract/crop, re-encode cut, concat
├── players.py           # moving-color roster, pick, presence rank (pure stdlib over PPM frames)
├── source.py            # multi-file (phone-split) --video list → one merged.mp4 (idempotent manifest)
├── doctor.py            # `hoopclips doctor` env/disk report + check_free_space() preflight
├── webapp/
│   ├── __init__.py      # serve() entry point wired by cli.py
│   ├── server.py        # ThreadingHTTPServer handler: multipart parse, AppState, all routes
│   └── index.html       # single-page app: upload form, clip review, labeler panel (M/O keys)
└── detectors/
    ├── __init__.py      # registry: get_detector(name), DetectorError types
    ├── manual.py        # CSV/JSON timestamp file → events (no ML deps)
    ├── stub.py          # deterministic events for tests
    ├── rim.py           # SHIPPED visual detector: orange-ball spikes in a fixed --rim region (cached scan)
    ├── passthrough.py   # pure-CV trajectory filter: drop spikes whose ball never travels below the rim
    ├── classical_make.py# OPT-IN classical orange-ball make/non_make re-scorer (stdlib logistic, no ML deps)
    ├── local_vlm.py     # offline Ollama VLM verify pass for rim candidates (urllib, no deps, never drops events)
    └── gemini.py        # Gemini video-understanding detector, gated on GEMINI_API_KEY
```

## Workdir layout (pipeline state lives on disk, human-inspectable)

```
<workdir>/
├── candidates.json      # detect output: list of CandidateEvent
├── clips.json           # cut output: per-clip {index, t, start, pre, post} — event offset within each clip
├── players.json         # players output: roster of moving colors + the picked player
├── players/             # thumbnail evidence: p01_blue_1.png … up to 3 per color
├── ranking.json         # rank output: per-event likely/unsure/unlikely + score
├── clip_players.json    # associate output: per-clip color→share map + presence players + any exact attributed player
├── review.html          # review output: every clip + verdict badge on one local page
├── review/              # cut output: clip_001_t12.0.mp4 ... (all candidates)
├── confirmed/           # human-selected keepers (moved here by `confirm` or by hand)
└── uncounted/           # real-looking makes that don't count (pre-game/warmup) — out of the reel
```

The confirm step is intentionally a **file-move convention**: a human can review clips in
Finder/QuickLook and drag keepers to `confirmed/`, or use `hoopclips confirm --keep 1,3-5,7`
(indices, ranges, or `all`). A clip that is a real-looking make but doesn't count toward the
game (a warmup / pre-game shot) goes to `uncounted/` via `--uncounted 5` (it stays out of the
reel and is captured as `make`+`counted:false`, never `non_make` — see Dataset capture).
`hoopclips status` reads the same workdir state and reports progress (including any uncounted
clips) plus the suggested next command.
No UI to build or maintain; the filesystem is the UI. (Research: candidate volume is ~25–70
clips/game → minutes of review.)

## Detector plugin contract

```python
class Detector(Protocol):
    name: str
    def detect(self, video: Path, **options) -> list[CandidateEvent]: ...
```

- Detectors return *candidate* events (`t` seconds, label, confidence, source). They never cut
  video — separation lets any detector drive the same downstream stages.
- Registry (`detectors/__init__.py`) maps name → factory; unknown names raise `DetectorError`
  listing what's available.
- `DetectorUnavailableError` distinguishes "this detector exists but can't run here"
  (e.g. gemini without `GEMINI_API_KEY`) from bad input.

### Built-in detectors

- **manual** — CSV (first column: seconds or `mm:ss(.ms)`; header optional) or JSON
  (`[12.5, ...]` or `{"events": [{"t": 12.5, ...}]}`). This is the always-works baseline and
  the integration point for the research's "scorekeeper sync" model (Glory League): any stat
  app that exports timestamps feeds this detector.
- **stub** — fixed events; keeps the test suite independent of ML and network.
- **gemini** — implements the research's "Gemini-only" pipeline shape: upload via File API,
  ask for made-basket timestamps as JSON, parse. Gated on `GEMINI_API_KEY`; raises
  `DetectorUnavailableError` with guidance otherwise. **Privacy (research finding): the free
  tier trains on uploads — use a paid-tier key for any youth footage.** Known weakness:
  timestamp drift on long videos → the report recommends 20–30-min chunking and a per-event
  verify pass; the demo implementation processes a single request and applies generous
  padding instead (documented limitation).

### Verify pass (`detectors/gemini_verify.py`, `verify` stage)

The documented "per-event verify pass" for the whole-video detector's unreliability, and a
precision filter for ANY detector's candidates. `verify_events(video, events)` extracts a few
frames (default 3) around each candidate, sends them inline to Gemini with a "was this a made
basket?" prompt, and keeps only confirmed makes (with the verify confidence attached). The
`hoopclips verify` stage rewrites `candidates.json` in place to the confirmed subset (left
untouched if zero are confirmed). Gated on `GEMINI_API_KEY`, frames-inline (no Files API
upload), best-effort per frame. Privacy: still sends youth-footage frames to Gemini — a local
VLM is the offline equivalent (research follow-up).

### Classical make verify (`detectors/classical_make.py`, IDEA-035) — OPT-IN, stdlib

An optional pure-stdlib second-stage that re-scores rim candidates make vs non_make with
**zero new runtime deps** — no numpy/sklearn/torch, just ffmpeg crop→PPM and integer
arithmetic. OFF by default; opt in with `--classical-verify` (detect option `classical=True`).
It mirrors the `local_vlm` / `passthrough` shape: a separate module operating on
`CandidateEvent`s, recall-safe (it re-scores confidence + note, never drops an event).

How it works: over a window after the rim spike it counts orange ball pixels in the rim ROI,
split into a rim band and a below-rim (net) band, and pools 4 features — `below_max`,
`below_mean`, lowest-ball-y fraction, `rim_max`. A **class-weighted logistic regression**
(trained offline in a /tmp venv on sklearn, then folded into raw-feature-space weights so
inference is a few multiply-adds — the StandardScaler is baked into the four hardcoded
constants, verified to reproduce sklearn to 1e-16) gives p(make). No model file ships; the
weights ARE the model.

Honest performance + the timing caveat: IDEA-034's POC reported ROC-AUC 0.84 for this
feature family, but that anchored the window on the *manual-corrected make time*. The live
verify pass receives rim candidates whose `t` is the rim-arrival SPIKE (the make lands
~0.9 s later, with spread). Re-measured on that deployment-faithful base, the shipped model
scores **5-fold CV ROC-AUC ~0.67, P/R/F1 ~0.64** (held-out 35% split AUC ~0.80, F1 ~0.67) on
31 game_long events — comparable to the local-VLM verify (4/6 ≈ 0.67), not 0.84. The stable
cue is `rim_max`: a clean make leaves less orange clutter at the rim than a rattling clank.
To reach the POC's 0.84, feed it the corrected make time rather than the raw spike (e.g. a
make-time hint from the rim detector) and grow the corrected-timing corpus, then refit.
Validated only on game_long (fixed camera); the moving-camera DJI footage is out of scope.

### Visual detectors — the primary local target (visual-main, 2026-06-13)

Per the 2026-06-13 re-scope (see PLAN.md "Long-term vision"), these are no longer mere
extension points: on fixed-camera quiet-gym footage the make signal is visual, so a visual
detector is the planned path to local, zero-upload automation. **Build order: scoreboard-OCR
first** when the score is on camera (near-perfect timing, cheapest), **else rim-ROI CV** plus a
make/miss clip classifier (research: ~90 % on Basketball-51 / ACA-Net). Both still slot in
behind the same `Detector` contract returning `CandidateEvent`s. Gemini bootstraps their
training labels and is retired once they match it against ground truth (never against Gemini
itself — agreement ≠ accuracy).

- **scorebug-ocr** — ScoreSight (MIT) + ~30-line score-change wrapper. A score delta gives
  event type (+1/+2/+3), team, and exact timing for free. Pad cuts ~12 s backwards (manual
  scorebugs lag the basket). *First choice when the scoreboard is in frame.*
- **rim-roi** — YOLO ball+rim + static rim ROI trigger for fixed-camera footage
  (research: real-game recall 0.97 / precision 0.44 → pair with a second-stage rim-crop
  make/miss classifier, e.g. trained on Basketball-51). Slots in as `detectors/rim_roi.py`
  returning the same `CandidateEvent` list; AGPL note: Ultralytics is AGPL-3.0.
- Cost of the switch: visual is no longer stdlib-only (needs OpenCV / a small model) and
  requires marking the rim region once per camera setup — accepted, because it is the only
  approach with the signal actually present in quiet-gym footage.

## Player roster → pick → rank (`players.py`, round 3)

Attribution stays unsolved (research SOTA ≈ 4.6 %), so the machine only claims what it can
deliver on fixed-camera footage and the output is explicitly a *hint*:

- **players** samples frame pairs (at candidate event times when `candidates.json` exists,
  else uniformly), finds moving pixels by frame differencing over small ffmpeg-extracted
  PPM frames (160 px wide, pure stdlib parsing — no PIL/numpy), names each moving pixel's
  color by hue bucket, and drops the frame's dominant color (the court — uncovered
  background registers as motion too). Colors with ≥ 5 % of total motion become roster
  entries `p01, p02, …` with cropped full-resolution thumbnails from the 3 highest-motion
  sample times saved under `<workdir>/players/` — the filesystem is the UI, as with
  `review/`. Both frames of a differencing pair come from ONE ffmpeg invocation
  (`extract_frame_pair`, `fps=1/gap` — round 4; halved rank wall time on the demo file).
  A color whose moving bbox stays small in *every* sample (min dimension < 15 % of frame
  height) gets an honest `"hint": "small object — possibly the ball, not a player"`;
  large unions (several same-colored players) are never hinted.
- **pick** records the selection (`--player p01` or `--player blue`) in `players.json`;
  unknown keys fail with the available roster listed.
- **rank** samples pairs at −1/0/+1 s around each candidate event and scores the picked
  color's share of moving pixels → `ranking.json` with `likely` (≥ 0.20), `unsure`,
  `unlikely` (≤ 0.05) verdicts and a suggested `confirm --keep` line. Rank orders the
  review; the human confirm step remains the precision filter.

Honest limits (also in README): a color roster merges same-colored players (a thumbnail's
bounding box spans *all* movers of that color); rank measures presence, not scoring.
Gemini-based roster/verify stays an extension point.

### Clip → player(s) association & per-player reels (`associate`, `assemble --player`)

`rank` answers "is *my picked* player here?" for one color; `associate` answers "*which*
players is each clip for?" across the whole roster, and persists it so a reel can be built
per player. `players.associate_events` reuses the same −1/0/+1 s frame-pair sampling as
`rank` but scores **every** roster color in one pass (`_event_color_shares`, shared with
`rank_events`), so multi-color association costs no extra ffmpeg work. Output is
`clip_players.json`: per clip, the `color_shares` map, the presence-hint `players` (every
roster id whose color cleared `PRESENCE_SHARE` = 0.20), and any `attributed_player`.

Two association sources, with deliberately different confidence:

- **Presence hint (CV)** — the `players` list. A clip belongs to a color above the
  threshold. Same-colored players still merge (the roster limit above); it is a hint, never
  ground-truth "who scored".
- **Exact attribution** — `attributed_player`, carried from the input. `CandidateEvent`
  gained an optional `player` field; the manual detector reads it from a 3rd CSV column or a
  JSON `"player"` field. When present this is reliable per-player data (the research's
  scorekeeper-sync model), not a guess, and is recorded alongside the hint.

`assemble` gained an optional `--player <key>`. `players.resolve_player` maps the key, in
order, to a roster id (`p01`), a roster color (`red`, may merge same-colored ids), the
picked display name, or an exact `attributed_player` label, and returns the set of clip
indices associated with that player from **either** source. `assemble` then filters
`confirmed/` to those indices before concatenating; with no `--player` the behaviour is
unchanged (all confirmed). An unknown key fails with exit 2 and lists the available roster
ids/colors plus any attributed labels. `associate` needs the roster (`players`) and the
candidates (`detect`) but **not** `pick` — it scores all colors, not just the selected one.

## Review page (`review` stage, round 4)

`hoopclips review` renders `<workdir>/review.html` — stdlib `html` only, relative paths,
no served assets: every `review/` clip as an inline `<video>` card with its rank verdict
badge and score (when `ranking.json` exists), the suggested `confirm --keep` command
ready to copy, and an "already confirmed" section. It is a *lens* over the workdir, not
state: regenerate any time, `confirm` still moves files, drag-to-`confirmed/` still works.

## Web UI (`webapp/server.py` + `webapp/index.html`)

`hoopclips serve` starts a stdlib `ThreadingHTTPServer` (default `127.0.0.1:8765`) and
serves one HTML page that drives the existing pipeline functions over JSON/multipart HTTP.
Single user, localhost only; no build step, no third-party runtime.

Routes: `GET /` (index page), `GET /api/state` (JSON snapshot, incl. the `uncounted` bucket),
`POST /api/upload` (multipart video + timestamps → detect + cut + players → snapshot),
`POST /api/confirm` (`{"keep":"1,3-5","uncounted":"2"}` — `keep`→`confirmed/`,
`uncounted`→`uncounted/`; at least one must be non-empty), `POST /api/assemble` (→ reel.mp4),
`GET /media/<rel>` (clips + thumbnails, HTTP range support for `<video>` seeking), `GET /reel`.

In the review grid each clip offers **Keep / Deny / Not counted** (mutually exclusive); the
Play-all overlay mirrors them with `K` / `D` / `N`. "Not counted" routes the clip to the
`uncounted/` bucket — a real-looking make that doesn't count toward the game (warmup /
pre-game) — kept out of the reel and captured as `make`+`counted:false` (see Dataset capture).

### Client-side labeler

The labeler panel in `index.html` lets the user mark basket timestamps directly in the
browser rather than sourcing them from a scorebook app.

**Key design choices:**

- **Object-URL local playback** — when the user drops a video file, the browser assigns
  it a `blob:` object URL (`URL.createObjectURL`). The `<video id="labelVideo">` element
  plays that URL directly from disk; no bytes are uploaded to the server until the user
  hits **Detect + cut clips**. This keeps even large game files fast to play.
- **`M` / `O` mark keys** — pressing `M` records `{ t: video.currentTime, note: "make" }`;
  pressing `O` records `{ t, note: "opponent" }`. The listener is only active while the
  labeler panel is visible, so keys don't fire during normal clip review.
- **Nudge + replay** — each mark in the sidebar has −2s / −½s / +½s / +2s buttons
  (clamped to `[0, video.duration]`) and a ⏪5s replay button (seeks to `t − 5` and
  calls `video.play()`). These let the user fine-tune a mark without rewatching the
  whole segment.
- **The marks → `#timestamps` seam** — clicking **Export labels.csv** triggers a
  browser-side CSV download of the current marks. The marks are also auto-populated
  into the timestamps textarea: when the user proceeds to **Detect + cut clips**, the
  server's `_materialize_timestamps` reads that textarea, writes it to disk as the
  input file, and feeds it to the manual detector — the unchanged upload/detect flow
  handles everything from that point.
- **`labels.csv` persist** — `_materialize_timestamps` always writes `labels.csv` to the
  workdir alongside the active detector input file. The CSV is the ground-truth artifact
  for future training: if the user re-uploads with new timestamps, the file is overwritten
  to reflect the final labeling session.

**What is and isn't automated-verified:**

- The server's `labels.csv` persist logic is covered by `tests/test_webapp.py`
  (`test_materialize_timestamps_writes_labels_csv`,
  `test_materialize_timestamps_labels_csv_from_json_escapes_notes`).
- The full upload → confirm → assemble path is covered by
  `test_full_flow_upload_confirm_assemble` in the same file (real HTTP, real ffmpeg,
  real video).
- The in-browser marking itself (key events, object-URL playback, nudge/replay, Export
  button) is **not covered by an automated test** — the repo has no JS test runner.
  That path is verified manually against a real browser; the only server-side artifact it
  produces (`labels.csv`) is what pytest covers.

## Dataset capture (`dataset.py`, on confirm)

`confirm` also persists the human's keep/reject decisions as training data for the future
visual classifier (see PLAN.md "Long-term vision"). For each decided clip it appends a row to a
central `dataset/manifest.jsonl` — one JSON object per labeled event: `game_id`, the
source-video identity, `event_index`, `t`, `label`, `counted` (see below), detector +
confidence + note, the crop `frames`, optional `venue`, `captured_at` — and writes a few
downscaled crop frames per event under `dataset/<game_id>/<clip>/fNN.png`, extracted from the
already-cut clip MP4s at the event offset read from `clips.json` (Approach A — no need to
re-open the original video).

**Three buckets, two label dimensions.** Each row carries `label` (`make`/`non_make`) and
`counted` (boolean: does it count toward the game score?):

| Bucket (workdir dir) | how it gets there | `label` | `counted` |
|----------------------|-------------------|---------|-----------|
| `confirmed/` | `--keep` / Keep | `make` | `true` |
| `uncounted/` | `--uncounted` / "Not counted" | `make` | `false` |
| `review/` (left over) | implicit deny | `non_make` | `false` |

The `uncounted/` bucket exists for the **pre-game-make trap**: a warmup / pre-game shot is
*visually* a real ball-through-hoop. If it were routed like a deny (left in `review/`) it would
be captured as a `non_make` and teach the visual make-detector that a genuine make is NOT a
make — poisoning the data. So `--uncounted` moves the clip to its own `uncounted/` dir *before*
capture runs, and it is recorded as a positive `make` with `counted: false`. This preserves the
make signal honestly (the ball did go in) while any game-scoring/counting consumer filters on
`counted`. An uncounted clip is **never** labelled `non_make`. It is also excluded from the reel
(`assemble` reads `confirmed/` only). This mirrors the "presence hint, not attribution" honesty
framing used elsewhere: capture what the pixels show, flag the semantic caveat separately.
`capture()` returns `{"make", "non_make", "uncounted"}` where `uncounted` is the subset of
`make` rows with `counted: false`.

- **Automatic but opt-out**: runs at the end of `confirm`; skip with `--no-dataset`. The dir
  resolves to `$HOOPCLIPS_DATASET` else `dataset/` (gitignored), overridable with `--dataset`.
- **Best-effort**: a frame-extraction failure logs a warning and never fails `confirm`.
- **Idempotent upsert** keyed by `(video size, mtime, event_index)` — or `(game_id, index)` when
  no video identity is recorded: re-running `confirm` corrects rows instead of duplicating, so
  the manifest always reflects the final keep/uncounted/reject state (moving a clip between the
  three buckets and re-confirming flips its `label`/`counted` in place).
- **Local only** — nothing is uploaded; retaining youth-footage crops is a deliberate local act.

## ffmpeg strategy (research §C1, verified patterns)

- **Cut**: `ffmpeg -ss <start> -i <video> -t <dur> -c:v libx264 -preset veryfast -c:a aac`
  — re-encode for frame accuracy (stream copy snaps to keyframes and ruins short clips).
- **Concat**: concat demuxer with `-c copy` — lossless and safe because all clips were
  re-encoded with identical settings by the cut stage.
- Padding by cut source: the **caller** picks pre/post and passes them to `pipeline.cut`
  (no per-detector dict inside `cut` — IDEA-017 rejected that; `cut`'s own defaults stay the
  manual 4 s / 1 s). The split is a flat 2-way `pipeline.padding_for_source`:
  - **Manual** (user/scorekeeper mark — `/api/upload`, CLI manual): **4 s pre / 1 s post**.
    The mark IS the made-basket moment, so favour the lead-up over the aftermath.
  - **Auto / rim** (`/api/autolabel`, CLI rim `run`/`cut`): **3 s pre / 2 s post**. The rim
    event is the ball-arrives-at-the-rim moment, which LEADS the make by ~0.9 s (IDEA-001
    frame audit, event−make −0.9…+0.1 s). 3 s pre trims the over-long lead-in; 2 s post
    captures the ball going through (1 s post left only ~0.1 s and cut off the make).

  Both are clamped to [0, duration]; events past the end of the video are skipped with a
  warning. An explicit `--pre`/`--post` on the CLI overrides the per-source default.
- Binary discovery: `$HOOPCLIPS_FFMPEG` / `$HOOPCLIPS_FFPROBE` overrides, else `shutil.which`;
  missing binaries produce a clear actionable error (and let tests simulate absence).

## Error-handling convention

CLI exit codes: `0` success, `2` expected/input errors (bad path, empty events, missing
ffmpeg, unavailable detector) with a one-line actionable message on stderr, `1` unexpected
crashes. All pipeline functions raise typed exceptions; only `cli.py` converts them to exit
codes — keeps the library usable programmatically.

## Decisions log

| Decision | Rationale |
|---|---|
| Human-confirm over auto-attribution | Research headline finding; attribution SOTA unusable (4.63%) |
| Filesystem as confirm UI | Candidate volume is small; zero UI code to maintain overnight |
| argparse over click | stdlib only for runtime deps; test deps are the only installs |
| Re-encode cuts | Frame accuracy; concat-copy compatibility (research-verified pattern) |
| Detector = data-in/events-out | Lets manual (today) and CV/Gemini/OCR (later) share the pipeline |
| Gemini single-request (no chunking) | Demo simplicity; chunking documented as the production fix for timestamp drift |
| Color roster, not identity | Attribution is unsolved; moving-color clusters + thumbnails are what frame differencing can honestly deliver |
| Rank = presence hint | Orders the review queue; never auto-confirms — precision stays human |
| Benchmark appends, never overwrites | `benchmarks/RESULTS.md` + per-run JSON with git SHA make every change comparable |
| review.html = lens, not state | Confirm still moves files; the page is regenerable and needs no server |
| Roster evidence over filtering | 3 thumbnails + ball hint inform the human pick; nothing is silently dropped from the roster |
| **Visual-main (2026-06-13)** | Target footage is quiet gyms; audio's crowd-noise premise gives no recall there, and recall failure is unrecoverable. The signal is visual (rim/net or scoreboard) |
| **Gemini = bootstrap, not engine (2026-06-13)** | Upload + tokens + privacy cost every game; instead run it on a few games to draft labels, then retire once a local visual detector matches it |
| **Benchmark vs human ground truth, not vs Gemini (2026-06-13)** | Gemini's own recall is unverified; local-vs-Gemini agreement only proves local copied Gemini's errors. Both scored against human labels on held-out games |
| **Audio detector removed (2026-06-13)** | Quiet-gym footage has no crowd-noise signal — audio gave no recall, and recall failure is unrecoverable. Deleted entirely (IDEA-016), not even a re-ranker; visual is the replacement |
| **Dataset capture on confirm (2026-06-13)** | The confirm step's keep/reject already produces labels; persist them (manifest + crops) for the visual classifier. Automatic with a `--no-dataset` opt-out, gitignored, best-effort, idempotent upsert |
| **Object-URL labeler, no pre-upload (2026-06-14)** | Video plays via `blob:` URL — no server round-trip to label. Marks feed the unchanged `_materialize_timestamps` seam, so the labeler adds zero server-side surface area. |
| **labels.csv as ground-truth artifact (2026-06-14)** | The labeler's export and the server's persist write identical CSV; one artifact covers export, re-import, and future training input |
| **No JS test runner (2026-06-14)** | The labeler JS is browser-verified only; the server-side `labels.csv` persist (the only labeler-to-server contract) has a pytest test. Adding a headless JS suite is a documented follow-on. |
| **Clip→player association = hint + exact, never overstated (2026-06-14)** | Per-player reels need a clip→player record. Two sources kept distinct: CV presence (every roster color's motion share ≥ threshold — a hint, same-colored players merge) and an exact label carried on the event (`CandidateEvent.player`, the scorekeeper-sync path — reliable). `associate` writes `clip_players.json`; `assemble --player` filters confirmed clips on it. Default (no `--player`) is unchanged |
| **"Not counted" = third confirm bucket, captured make+counted:false (2026-06-15)** | A pre-game/warmup shot is *visually* a real make, so routing it like a deny (left in `review/`) would capture it as `non_make` and poison the visual make-detector. Instead `--uncounted` / the UI's "Not counted" moves it to its own `uncounted/` dir before capture and records it as a positive `make` with `counted: false` — preserves the make signal honestly while game-scoring consumers filter on `counted`. Excluded from the reel; never labelled `non_make` |
