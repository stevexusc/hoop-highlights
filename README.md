# hoopclips — basketball player highlight generator (demo)

Cuts a highlight reel of one player's made baskets out of a full-game MP4.

Built around a measured division of responsibility: anonymous tracking and human-seeded
spotlighting are practical, while reliable named-scorer attribution from one uninstrumented
amateur-game camera is not implemented. What works today is **automation finds candidate
moments and a human confirms them**. Trusted scorekeeper labels remain exact when imported.

```
game.mp4 ──detect──▶ candidates.json ──cut──▶ review/*.mp4 ──(human confirms)──▶ confirmed/ ──assemble──▶ reel.mp4
            │                                      ▲                                              ▲
            └─players──▶ roster ──pick──▶ rank ────┤   (optional: order the review by YOUR player) │
            │                          review.html ┘   (optional: every clip + verdict on one page)│
            └─players──▶ associate ──▶ clip_players.json ───────────────────────────────────────── ┘
                         (each clip → which player(s); then assemble --player <id|color|name>)
```

Confirming a game also writes the human's keep/reject decisions — a labeled `manifest.jsonl`
plus crop frames — into a central `dataset/` (opt out with `hoopclips confirm --no-dataset`).
That corpus feeds the planned local visual detector; see `docs/ARCHITECTURE.md`.

## Install

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e . && pip install -r requirements.txt   # runtime is stdlib-only; reqs are test deps
# ffmpeg required: brew install ffmpeg
```

## Usage

```bash
# 1. Detect candidates — manual detector reads timestamps (seconds or mm:ss) from CSV/JSON.
#    Get them from a scorekeeper app export, a scorebook, or jot them while watching.
hoopclips detect --video game.mp4 --detector manual --timestamps makes.csv --workdir out/

# (or, with a paid-tier Gemini key: AI finds the made baskets for you)
GEMINI_API_KEY=... hoopclips detect --video game.mp4 --detector gemini --workdir out/

# (optional) verify each candidate with Gemini on a few frames — keeps only confirmed makes
GEMINI_API_KEY=... hoopclips verify --video game.mp4 --workdir out/

# 2. Cut padded candidate clips (default 4 s pre-roll, 4 s post-roll)
hoopclips cut --video game.mp4 --workdir out/

# 2.5 Check where you're up to at any point
hoopclips status --workdir out/

# (optional) 2.6 Player pick: scan for the distinct moving clothing colors, check the
# thumbnail evidence in out/players/ (up to 3 per color; small fast objects get a
# "possibly the ball" hint), pick yours, and rank the candidates by presence.
hoopclips players --video game.mp4 --workdir out/
hoopclips pick --workdir out/ --player c01           # or by color: --player blue
hoopclips rank --video game.mp4 --workdir out/       # → likely/unsure/unlikely + suggested --keep

# 3. Confirm: open the one-page review (every clip + verdict badge + the keep command),
#    or browse out/review/ in QuickLook — then keep the clips that show YOUR player
hoopclips review --workdir out/                      # → out/review.html
hoopclips confirm --workdir out/ --keep 1,3-5,7      # indices, ranges, or 'all'
#   ...or just drag keeper files to out/confirmed/

# 4. Assemble the reel (chronological order)
hoopclips assemble --workdir out/ --out reel.mp4

# (optional) 4.5 Per-player reel: associate each clip with the player(s) it shows, then
# assemble just one player's confirmed clips. associate scores EVERY roster color per clip
# (presence hint) and records any exact player carried from the timestamps (see below).
hoopclips associate --video game.mp4 --workdir out/    # → out/clip_players.json
hoopclips assemble --workdir out/ --out sam.mp4 --player blue     # by roster color
hoopclips assemble --workdir out/ --out sam.mp4 --player c01      # coarse color-hint id
hoopclips assemble --workdir out/ --out sam.mp4 --player jersey-23  # by exact attribution
# project aliases are separate: p00 is the one-time Primary player default; p01..p05
# are deliberate per-clip human overrides in the browser
#   (no --player → the whole team's confirmed clips, exactly as before)

# reusable, local Player 1 appearance learning (macOS)
hoopclips learn-player --profile player-profiles/player-1 --name "Player 1 (#15)" \
  --reference approved-front.jpg --reference approved-back.jpg \
  --hard-negative previously-wrong-player.jpg
hoopclips match-player --video next-game.mp4 --workdir next-out/ \
  --profile player-profiles/player-1
# → next-out/player_matches.json + red-box previews in next-out/player_matches/tagged/

# fully-local visual detection (no crowd noise needed): scan a fixed rim region
hoopclips detect --video game.mp4 --detector rim --rim 820,250,140,110 --workdir out/
#   (offline verify: a local Ollama VLM checks each rim candidate — set HOOPCLIPS_OLLAMA_URL; never a cloud API)

# phone-split recording? pass the parts in order — merged once into out/merged.mp4
hoopclips detect --video part1.mp4 part2.mp4 --detector rim --rim 820,250,140,110 --workdir out/

# check the machine is ready (ffmpeg + free disk) before a run
hoopclips doctor

# detect+cut in one step:
hoopclips run --video game.mp4 --detector manual --timestamps makes.csv --workdir out/
```

## Web UI (graphical, local)

A single-page local app over the same pipeline — drag a video in, paste the made-basket
times, watch the clips, click Keep/Deny, assemble the reel. No build step and no
third-party runtime: it's the stdlib `http.server` serving one HTML page (the natural
evolution of `review.html`), and it drives the same `detect → cut → confirm → assemble`
library functions.

```bash
hoopclips serve --workdir out/            # opens http://127.0.0.1:8765/ in your browser
hoopclips serve --workdir out/ --port 9000 --no-browser
```

What it does: drop a local video file (mp4/mov/webm) and paste the made-basket times
(one per line, seconds or `mm:ss`, optional `,note`) — or drop a CSV/JSON onto the box.
The backend runs detection and cutting, then shows every candidate as an inline `<video>`
card. Review Player 1 (#15) explicitly as a made shot, assist, or not a #15 highlight;
simple visibility is never treated as an action. Name the project **Primary player** once
if useful. An untouched kept clip resolves to `p00` with `source: default`;
a scorekeeper label resolves with `source: imported`; a deliberate per-clip correction uses
`source: human`. Assemble all confirmed clips by default or apply an explicit scorer filter.
Single user, localhost only.

### Label a game in the browser

If you don't have timestamps yet, the UI includes a built-in labeler — no scorebook app
required. Drop one or more game videos, then click **Mark shots manually** next to
**Auto-label shots**. The videos play locally (no upload to the server):

- Press **`M`** at the moment of each made basket — your player's or the team's,
  depending on what you're capturing.
- Press **`O`** for an opponent basket (marks it with an `opponent` note so you can
  filter later).
- Use the **−2s / −½s / +½s / +2s** nudge buttons to fine-tune a mark's timestamp, or
  **⏪5s** to jump back 5 seconds and replay around it.
- The live sidebar shows every mark as you add them.
- With multiple files, use the Part selector or ← / → buttons to review each video.
  Marks are shown in that part's local time and are automatically converted to the
  combined timeline before clips are cut.

When you're done, hit **Export labels.csv** to download the timestamps, or paste them
into the timestamps box and click **Detect + cut clips** to run the full pipeline directly.
The server also persists the marks as `labels.csv` in the workdir on upload — that file
is the ground-truth artifact for training the local visual detector later. Marks created
with **Mark shots manually** are also saved locally as a benchmark for that exact set of
video parts. When you later run **Auto-label shots** on the same files, the app reports
recall against your tags (±1 second) and saves timing errors, unmatched detections, and
clip coverage as `manual_benchmark_report.json`. Precision and F1 are reported only for
explicitly exhaustive labels or reviewed time ranges. A selected player's marks do not
label every other basket a false positive. These tags measure future detector
changes; they never masquerade as auto-detected makes or leave your machine.

### Auto-label (no timestamps needed)

Don't want to mark by hand? Drop one or more videos and the app **auto-detects each
video's hoop separately** — a
median of sampled frames joins the static rim fragments and draws an adjustable box over
the whole opening. The first video's box is shown for optional adjustment; when you click
**Auto-label shots**, the remaining videos are scanned automatically and sent with their
own boxes. The fully-local **rim detector** runs each source separately, offsets its events
into the combined timeline, and cuts
candidate clips straight into the Keep/Deny review — no cloud, no timestamps. Orange
pixels only seed compact ball candidates; the detector then tracks the same ball-sized
blob downward through the centre of the rim. Tracked crossings and uncertain observations
are distinguished in review; a failed track is not automatically a missed basket.
Keep/Deny remains the final human check. Fixed-camera footage only
(the hoop-find assumes the rim doesn't move); on handheld/panning video, mark by hand
instead.

### Shot timing and review safety (v0.8.0)

- Every video part gets its own hoop calibration, even when dimensions match. Use the
  part selector to check or adjust that part's boxes. Automatic geometry includes the
  physical opening separately from the padded analysis crop.
- Inconclusive 15-fps tracking expands to one second before/four seconds after the
  proposal, then retries at 30 fps. These are bounded crop scans, not whole-game frames
  loaded into memory. Occlusion or conflicting tracks remain uncertain.
- Verified crossings supply a refined clip anchor. The original timestamp, manual
  player label, and proposal identity remain intact. Default clips use four seconds on
  either side of the anchor and stop at source-part boundaries.
- Review can show all candidates, tracked baskets, or uncertain shots; counts remain
  visible. Retaining uncertainty increases review workload and does not establish precision.
- Training export uses only explicit Keep/Deny decisions. Hidden or unreviewed clips
  never become negatives. CLI denials use `confirm --deny 2,4`; Deny-only submissions
  are supported, and corrections remove obsolete negative labels on the next capture.
- Recuts encode into staging first. Previous clips and decisions move into recoverable
  `previous-review/before-shot-recut-*` folders; unique event identities carry reviews
  forward. Ambiguous legacy mappings stay archived, never assigned by a reused index.
- `cache/*/shot_detection_diagnostics.jsonl` records the evidence, reasons, sample times,
  and configuration for each decision. Compatible completed checks resume on rerun;
  changed source, geometry, proposal context, or verification settings invalidate them.

Local footage regression and full-game audit commands:

```sh
PYTHONPATH=src .venv/bin/pytest -q tests/test_shot_accuracy.py tests/test_shot_ui.py tests/test_known_plays.py
PYTHONPATH=src .venv/bin/python tools/shot_accuracy_audit.py \
  --full --calibration benchmarks/shot_geometry_20260809.json \
  --out benchmarks/results/20260915-shot-accuracy/full
PYTHONPATH=src .venv/bin/python tools/verify_shot_output.py \
  --workdir benchmarks/results/20260915-shot-accuracy/full --render
```

The supplied geometry belongs to the local August recording, not arbitrary new footage.
Private-footage tests skip when those files are absent. See
[`docs/SHOT_ACCURACY_IMPLEMENTATION_PLAN.md`](docs/SHOT_ACCURACY_IMPLEMENTATION_PLAN.md)
for the implementation and evaluation requirements.

> **Google Drive link?** Neither the browser nor an API can read a Drive file directly —
> download it first (it must be "anyone with the link"), then drop the downloaded file.
> A built-in "paste a Drive share URL" download path is a documented follow-on, not in
> this MVP.

## Large videos (real games are 100 MB – 5 GB)

No stage ever loads the whole file: `cut` input-seeks to each clip, and `--start/--end`
confine detection to a slice of a long game.

```bash
# only look at part of the game (seconds or mm:ss)
hoopclips detect --video game.mp4 --detector manual --timestamps makes.csv --workdir out/ --start 12:00 --end 24:00
```

## Motion hints, scorer attribution, and future spotlighting

The legacy `players` command finds broad **moving-color regions** and saves thumbnail
evidence to `out/players/`. Its `c01`, `c02`, … identifiers are motion/presence hints only:
they can merge teammates and include the ball, shadows, or background changes. They are
never reused as player identities, spotlight targets, or scorer truth.

Scorer attribution is independent. `p00` is the stable project Primary alias. Trusted
imported events take precedence over that default, and a deliberate human correction takes
precedence over an import. The persisted record always carries `default`, `imported`, or
`human` provenance. Spotlight target and target-presence state have separate fields and are
not used to infer the scorer.

### Reusing reviewed Player 1 corrections on future video

On macOS, `learn-player` builds a private local appearance profile from tight crops the
user has approved. A correction can also supply the previous wrong person as a
`--hard-negative`; this matters when several players wear similar dark jerseys.
`match-player` samples three frames around every event in `clips.json`, combines Apple's
on-device person/pose detection, clothing-color evidence, image feature prints, and hard
negatives, then writes red-rectangle previews and a machine-readable ranking.

The profile starts in **Learning** mode with automatic tags disabled. Once the user enables
`automatic_eligible`, the web pipeline marks only strong, separated `confident` matches as
assisted **Player 1 present** tags. Ambiguous, occluded, or same-uniform cases remain
untagged for review. Neither result changes scorer attribution. Add each confirmed
correction as another positive crop and its wrong proposal as a hard negative so the local
profile improves over time. Profile crops live under ignored `player-profiles/` and are not
uploaded.

`associate` extends this into a per-clip **clip → player(s)** record (`clip_players.json`)
that `assemble --player` filters on. There are two honest sources, and the README is careful
not to overstate either:

- **Presence hint (CV).** `associate` scores *every* motion color's share per clip; a
  clip "belongs to" a color above the presence threshold. This is a hint, **not** verified
  attribution — same-colored players still merge into one roster color.
- **Exact (scorekeeper / jersey label).** If your timestamps carry a player label (a 3rd CSV
  column, or a `"player"` field in JSON), that attribution is exact, not a guess —
  `assemble --player jersey-23` then pulls precisely the clips that label marked. This is the
  reliable per-player path; use it whenever your scorebook records who scored.

`makes.csv` example (the optional 3rd column is the exact player attribution):

```csv
time,note,player
04:12,layup left side,jersey-23
11:38,three top of key,
15:02,fast break,Sam
```

## Detectors

| name | what it does |
|---|---|
| `manual` | timestamps from CSV/JSON — always works, no dependencies |
| `rim` | **visual, fully local**: scans a calibrated rim region (`--rim x,y,w,h`), refines tracked crossings, and retains uncertainty for review. Recalibrate when camera framing changes. Optional offline Ollama-VLM verification (`HOOPCLIPS_OLLAMA_URL`; `--no-verify` to skip). |
| `gemini` | Gemini video understanding finds made baskets; needs `GEMINI_API_KEY`. ⚠️ Use a **paid-tier** key for youth footage — the free tier may train on uploads. |
| `stub` | fixed events, for tests |

Rim-ROI computer vision (fixed-camera footage) and scorebug-OCR (livestream recordings) are
documented extension points — see `docs/ARCHITECTURE.md`.

## Limitations (honest, by design)

- It does **not** infer a named player or scorer from pixels. It can preserve trusted imported
  scorer labels and explicit human corrections with provenance.
- Human-seeded, clip-local spotlight tracking is planned and benchmark-gated; no tracker is
  selected until it passes the frozen real-footage fixture on the supported Mac. The macOS
  appearance matcher suggests a player box on sampled frames; it is not temporal tracking.
- `associate`'s per-clip player presence is a **CV hint** (motion share per roster color), so
  `assemble --player <color>` can include clips that merely *show* that color, and merges
  same-colored players. The exact path is a labeled timestamp (`--player jersey-23`); prefer
  it when your scorebook records who scored. Either way the confirm step still filters.
- Gemini detector: timestamps can drift on long videos (single-request demo implementation;
  production fix is 20–30-min chunking — documented in ARCHITECTURE.md). Recall on amateur
  footage is unbenchmarked — spot-check against the scorebook.
- Re-encode cutting is intentionally not lossless-fast; correctness over speed for short clips.

## Development

Human-edited reels can supply source-local clipping examples without inventing
made-basket labels. See [Edit examples for automatic clipping](docs/EDIT_EXAMPLES_FOR_AUTO_CLIPPING.md)
for importing recovered edits, evaluating proposed clip ranges, and keeping whole
games together in development/test splits. Private examples live under `dataset/`.

```bash
source .venv/bin/activate
pytest                     # BDD suite — features/ holds the .feature specs
python benchmarks/run.py   # accuracy + timing benchmark; appends to benchmarks/RESULTS.md
```

Docs: `docs/PLAN.md` (scope/milestones), `docs/ARCHITECTURE.md` (design + extension points),
`WORKLOG.md` (build journal with real test output).
