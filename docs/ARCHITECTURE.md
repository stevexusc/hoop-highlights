# ARCHITECTURE — hoopclips

*2026-06-11. Rationale citations refer to `claude_knowledge/investigation/basketball-highlight-generation/REPORT.md`.*

## Design center

Detection of made baskets is cheap and automatable. Anonymous tracking and human-seeded,
clip-local spotlighting are also practical, but reliable named-scorer attribution from one
uninstrumented amateur-game camera is a separate, unimplemented problem. The architecture
therefore keeps spotlight target, target presence, and scorer attribution independent and
preserves the provenance of defaults, human corrections, and trusted imports.

## Module layout

```
src/hoopclips/
├── __init__.py          # version
├── cli.py               # argparse CLI: detect | cut | confirm | assemble | status | players | pick | rank | associate | review | run | serve
├── events.py            # CandidateEvent dataclass + candidates.json (de)serialization
├── annotations.py       # p00 Primary alias + independent scorer/presence/spotlight state
├── selection_evidence.py # append-only local Primary-player learning evidence
├── spotlight_metrics.py # backend-neutral frozen-fixture scoring
├── pipeline.py          # stage orchestration + workdir layout
├── ffmpeg.py            # ffmpeg/ffprobe discovery, probe, frame extract/crop, re-encode cut, concat
├── players.py           # coarse cXX motion/color hints, pick, presence rank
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
    ├── rim.py           # SHIPPED visual detector: cached colour-seeded rim scan
    ├── passthrough.py   # compact-ball component tracking + centred downward rim crossing
    ├── local_vlm.py     # offline Ollama VLM verify pass for rim candidates (urllib, no deps, never drops events)
    └── gemini.py        # Gemini video-understanding detector, gated on GEMINI_API_KEY
```

## Workdir layout (pipeline state lives on disk, human-inspectable)

```
<workdir>/
├── candidates.json      # detect output: list of CandidateEvent
├── clips.json           # source identity + clip bounds, original t, anchor_t, crossing_t, provenance/status
├── players.json         # legacy filename: cXX motion/color hints + selected hint
├── players/             # thumbnail evidence: c01_blue_1.png … up to 3 per color
├── player_annotations.json # p00 name, human scorer overrides, presence, spotlights
├── selection_evidence.jsonl # append-only local seeds/proposals/corrections/outcomes
├── ranking.json         # rank output: per-event likely/unsure/unlikely + score
├── clip_players.json    # associate output: per-clip color→share map + presence players + any exact attributed player
├── review.html          # review output: every clip + verdict badge on one local page
├── review/              # cut output: clip_001_t12.0.mp4 ... (all candidates)
└── confirmed/           # human-selected keepers (moved here by `confirm` or by hand)
```

The confirm step is intentionally a **file-move convention**: a human can review clips in
Finder/QuickLook and drag keepers to `confirmed/`, or use `hoopclips confirm --keep 1,3-5,7`
(indices, ranges, or `all`). `hoopclips status` reads the same workdir state and reports
progress plus the suggested next command.
The local browser UI provides playback, review status filters, and role annotations.
Candidate volume depends on footage and uncertainty policy; measure it for each run.

## Shot accuracy contracts (v0.8.0)

`CandidateEvent.t` remains the immutable proposal/import time. `crossing_t` is optional;
`anchor_t` uses it only for a rim event marked `verified_make`. Manual sources always
anchor on their own timestamps. `offset()` translates all time fields exactly once.
Part/hoop IDs and source bounds survive detection, merging, serialization, and cutting.
The confidence value is a tracking heuristic, not a calibrated probability.

The trajectory stage computes masks and tracks once per analysis window/strictness,
then evaluates alternate crossing planes. Its ordinary window is -0.4/+1.1 seconds at
15 fps; inconclusive cases expand to -1/+4 and then retry at 30 fps. Multiple tracks or
missing evidence stay uncertain. Alternate planes on the same track do not count as
different baskets. A closer independent proposal prevents stealing another event's crossing.

An optional `(left, right, y)` opening in source coordinates separates the physical hoop
from crop padding. Browser auto-calibration submits this geometry per hoop/part. Manual
box edits use the legacy geometry fallback; they are never silently moved to another part.
Equal image dimensions do not imply equal camera framing.

Diagnostics are append-only JSONL under the scan cache. A verification key binds source
metadata, geometry, the complete proposal context, tracker version, and options. Each
completed record stores the resulting event and inclusion decision. Extraction failures
are retried; a truncated final log line is ignored. Raise `VERIFICATION_VERSION` for
tracking behavior changes and `PIXEL_PREDICATE_VERSION` for segmentation changes.

Cutting stages all new clips before installing them and records exact bounds and source
truncation. Prior review state is archived. Decisions remap only through unique proposal
identity, or exact legacy time with a matching recorded source signature. A failed encode
leaves the current review intact. Unmatched decisions remain recoverable in the archive.

Benchmarks use maximum-cardinality, minimum-error one-to-one timestamp matching.
They distinguish original-trigger matches, refined matches, tracked matches, uncertain
counts, and actual clip coverage. Precision requires exhaustive truth scope; unknown or
selected-player labels cannot measure global false positives. The ten local regression
windows are development checks, not held-out evidence of generalization.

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

## Motion/color hints → pick → rank (`players.py`, round 3)

This compatibility workflow is explicitly a *hint*. It does not provide identity:

- **players** samples frame pairs (at candidate event times when `candidates.json` exists,
  else uniformly), finds moving pixels by frame differencing over small ffmpeg-extracted
  PPM frames (160 px wide, pure stdlib parsing — no PIL/numpy), names each moving pixel's
  color by hue bucket, and drops the frame's dominant color (the court — uncovered
  background registers as motion too). Colors with ≥ 5 % of total motion become hint
  entries `c01, c02, …` with cropped full-resolution thumbnails from the 3 highest-motion
  sample times saved under `<workdir>/players/` — the filesystem is the UI, as with
  `review/`. Both frames of a differencing pair come from ONE ffmpeg invocation
  (`extract_frame_pair`, `fps=1/gap` — round 4; halved rank wall time on the demo file).
  A color whose moving bbox stays small in *every* sample (min dimension < 15 % of frame
  height) gets an honest `"hint": "small object — possibly the ball, not a player"`;
  large unions (several same-colored players) are never hinted.
- **pick** records the selection (`--player c01` or `--player blue`) in `players.json`;
  unknown keys fail with the available roster listed.
- **rank** samples pairs at −1/0/+1 s around each candidate event and scores the picked
  color's share of moving pixels → `ranking.json` with `likely` (≥ 0.20), `unsure`,
  `unlikely` (≤ 0.05) verdicts and a suggested `confirm --keep` line. Rank orders the
  review; the human confirm step remains the precision filter.

Honest limits (also in README): a color hint merges same-colored players (a thumbnail's
bounding box spans *all* movers of that color); rank measures presence, not scoring. The
`cXX` namespace is never reused for a player identity or spotlight target.
Gemini-based roster/verify stays an extension point.

### Presence hints, scorer resolution, and filtered reels

`rank` answers "is this picked color here?"; `associate` records which coarse color hints
cross the presence threshold. `players.associate_events` reuses the same −1/0/+1 s sampling as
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

Scorer resolution is separate: a deliberate human override wins, then a trusted imported
`CandidateEvent.player`, then project alias `p00` with `source: default`. Only overrides are
stored per clip; the Primary name is project metadata. `assemble` defaults to all confirmed
clips and may filter by resolved `p00..p05`, Primary name, or imported label. If no resolved
scorer matches, legacy `cXX`/color presence filtering remains an explicit compatibility
fallback—not an identity claim.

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

Routes: `GET /` (index page), `GET /api/state` (JSON snapshot), `POST /api/upload`
(multipart video + timestamps → detect + cut + players → snapshot), `POST /api/confirm`
(`{"keep":"1,3-5"}`), `POST /api/assemble` (→ reel.mp4), `GET /media/<rel>` (clips +
thumbnails, HTTP range support for `<video>` seeking), `GET /reel`.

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
source-video identity, `event_index`, `t`, `label` (`make` for kept clips, `non_make` only
for explicitly denied clips), detector + confidence + note, the crop `frames`, optional `venue`,
`captured_at` — and writes a few downscaled crop frames per event under
`dataset/<game_id>/<clip>/fNN.png`, extracted from the already-cut clip MP4s at the event
offset read from `clips.json` (Approach A — no need to re-open the original video).

Human denials persist in `player_annotations.json` under `shot_reviews` and remap by
event identity on recut. Unmarked, filter-hidden, and unavailable clips are excluded.
Each capture refreshes the current game's labelled snapshot, removing obsolete negative
rows after a correction while preserving other games. Legacy pending clips are never
implicitly treated as human denials. CLI users can submit `confirm --deny 2,4`.

- **Automatic but opt-out**: runs at the end of `confirm`; skip with `--no-dataset`. The dir
  resolves to `$HOOPCLIPS_DATASET` else `dataset/` (gitignored), overridable with `--dataset`.
- **Best-effort**: a frame-extraction failure logs a warning and never fails `confirm`.
- **Idempotent upsert** keyed by `(video size, mtime, event_index)` — or `(game_id, index)` when
  no video identity is recorded: re-running `confirm` corrects rows instead of duplicating, so
  the manifest always reflects the final keep/reject state.
- **Local only** — nothing is uploaded; retaining youth-footage crops is a deliberate local act.

## ffmpeg strategy (research §C1, verified patterns)

- **Cut**: `ffmpeg -ss <start> -i <video> -t <dur> -c:v libx264 -preset veryfast -c:a aac`
  — re-encode for frame accuracy (stream copy snaps to keyframes and ruins short clips).
- **Concat**: concat demuxer with `-c copy` — lossless and safe because all clips were
  re-encoded with identical settings by the cut stage.
- Padding default: 4 s pre-roll / 4 s post-roll around the event timestamp. The balanced
  window keeps both the play's lead-up and a completed basket when an early detector trigger
  precedes the ball dropping through the net. Clamped to [0, duration]; later events are skipped
  with a warning.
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
