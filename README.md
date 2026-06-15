# hoopclips — basketball player highlight generator (demo)

Cuts a highlight reel of one player's made baskets out of a full-game MP4.

Built on a key research finding (see `docs/`): no software — open-source or commercial —
reliably attributes a made basket to a *specific player* automatically. What works is
**AI/automation finds the candidate moments, a human spends a few minutes confirming which
ones show the target player**. hoopclips implements exactly that loop:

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
Each row carries `label` (`make`/`non_make`) and `counted` (does it count toward the game?):
kept clips → `make`+`counted:true`, `--uncounted` clips → `make`+`counted:false` (pre-game /
warmup baskets — a real make for the visual detector, but excluded from the game score), and
the clips left under review → `non_make`. That corpus feeds the planned local visual
detector; see `docs/ARCHITECTURE.md`.

## Install

One command bootstraps everything and launches the web UI — it creates the `.venv`,
editable-installs the package, runs the `hoopclips doctor` dependency check (ffmpeg +
free disk; it also reports the optional Ollama VLM / `GEMINI_API_KEY` detectors), then
serves:

```bash
./run.sh                 # → http://127.0.0.1:8765/ ; re-running just (re)starts the server
./run.sh game1 --port 9000 --no-browser   # serve ./game1; flags pass through to `hoopclips serve`
make serve               # same thing; `make setup` bootstraps without serving
```

`run.sh` is idempotent — the first run installs, later runs skip straight to the dependency
check + launch. If ffmpeg is missing it stops with the install hint (`brew install ffmpeg`).

<details><summary>Manual install (equivalent steps)</summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e . && pip install -r requirements.txt   # runtime is stdlib-only; reqs are test deps
# ffmpeg required: brew install ffmpeg
hoopclips doctor                                       # verify the setup
```

</details>

## Usage

```bash
# 1. Detect candidates — manual detector reads timestamps (seconds or mm:ss) from CSV/JSON.
#    Get them from a scorekeeper app export, a scorebook, or jot them while watching.
hoopclips detect --video game.mp4 --detector manual --timestamps makes.csv --workdir out/

# (or, with a paid-tier Gemini key: AI finds the made baskets for you)
GEMINI_API_KEY=... hoopclips detect --video game.mp4 --detector gemini --workdir out/

# (optional) verify each candidate with Gemini on a few frames — keeps only confirmed makes
GEMINI_API_KEY=... hoopclips verify --video game.mp4 --workdir out/

# 2. Cut padded candidate clips. Padding is chosen by detector: manual marks land on the
#    make → 4 s pre / 1 s post; rim (auto) events lead the make → 3 s pre / 2 s post.
#    Override either with --pre/--post.
hoopclips cut --video game.mp4 --workdir out/

# 2.5 Check where you're up to at any point
hoopclips status --workdir out/

# (optional) 2.6 Player pick: scan for the distinct moving clothing colors, check the
# thumbnail evidence in out/players/ (up to 3 per color; small fast objects get a
# "possibly the ball" hint), pick yours, and rank the candidates by presence.
hoopclips players --video game.mp4 --workdir out/
hoopclips pick --workdir out/ --player p01           # or by color: --player blue
hoopclips rank --video game.mp4 --workdir out/       # → likely/unsure/unlikely + suggested --keep

# 3. Confirm: open the one-page review (every clip + verdict badge + the keep command),
#    or browse out/review/ in QuickLook — then keep the clips that show YOUR player
hoopclips review --workdir out/                      # → out/review.html
hoopclips confirm --workdir out/ --keep 1,3-5,7      # indices, ranges, or 'all'
#   ...or just drag keeper files to out/confirmed/
#   Set aside a real-looking make that doesn't count toward the game (warmup / pre-game):
hoopclips confirm --workdir out/ --keep 1,3 --uncounted 5   # 5 → out/uncounted/ (out of the
#   reel; captured as a positive make with counted:false so the make signal isn't lost and the
#   visual detector is NOT taught that a genuine ball-through-hoop is a non_make)

# 4. Assemble the reel (chronological order)
hoopclips assemble --workdir out/ --out reel.mp4

# (optional) 4.5 Per-player reel: associate each clip with the player(s) it shows, then
# assemble just one player's confirmed clips. associate scores EVERY roster color per clip
# (presence hint) and records any exact player carried from the timestamps (see below).
hoopclips associate --video game.mp4 --workdir out/    # → out/clip_players.json
hoopclips assemble --workdir out/ --out sam.mp4 --player blue     # by roster color
hoopclips assemble --workdir out/ --out sam.mp4 --player p01      # by roster id
hoopclips assemble --workdir out/ --out sam.mp4 --player jersey-23  # by exact attribution
#   (no --player → the whole team's confirmed clips, exactly as before)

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
times, watch the clips, click Keep / Deny / Not counted, assemble the reel. No build step and no
third-party runtime: it's the stdlib `http.server` serving one HTML page (the natural
evolution of `review.html`), and it drives the very same `detect → cut → players →
confirm → assemble` library functions.

```bash
./run.sh                                  # bootstrap (if needed) + dependency check, then serve ./out
hoopclips serve --workdir out/            # already installed? opens http://127.0.0.1:8765/ in your browser
hoopclips serve --workdir out/ --port 9000 --no-browser
```

What it does: drop a local video file (mp4/mov/webm) and paste the made-basket times
(one per line, seconds or `mm:ss`, optional `,note`) — or drop a CSV/JSON onto the box.
The backend runs detect + cut + players, then the page shows the moving-color roster
thumbnails and every cut clip as an inline `<video>` card. Keep the clips that show your
player; if a clip is a real-looking make that doesn't count toward the game (a warmup /
pre-game shot), mark it **Not counted** instead — it's kept out of the reel and recorded as
a positive make with `counted:false` (so it never poisons the dataset as a `non_make`). Hit
**Confirm kept clips** (dataset capture fires automatically, as with the CLI), then
**Assemble reel** to concat the kept clips and play the result inline. Single user,
localhost only.

### Label a game in the browser

If you don't have timestamps yet, the UI includes a built-in labeler — no scorebook app
required. Drop your video file in the upload area, then click **or label it in the
browser**. The video plays locally (no upload to the server):

- Press **`M`** at the moment of each made basket — your player's or the team's,
  depending on what you're capturing.
- Press **`O`** for an opponent basket (marks it with an `opponent` note so you can
  filter later).
- Use the **−2s / −½s / +½s / +2s** nudge buttons to fine-tune a mark's timestamp, or
  **⏪5s** to jump back 5 seconds and replay around it.
- The live sidebar shows every mark as you add them.

When you're done, hit **Export labels.csv** to download the timestamps, or paste them
into the timestamps box and click **Detect + cut clips** to run the full pipeline directly.
The server also persists the marks as `labels.csv` in the workdir on upload — that file
is the ground-truth artifact for training the local visual detector later.

### Auto-label (no timestamps needed)

Don't want to mark by hand? Drop your video and the app **auto-detects the hoop** — a
median of sampled frames finds the static orange rim and draws an adjustable box over it
(drag the body to move, the corner to resize; one-time per camera angle). Click
**Auto-label (find makes)** and the fully-local **rim detector** runs server-side, cutting
candidate clips straight into the Keep/Deny review — no cloud, no timestamps. It's
recall-first (it catches every make but over-triggers, ~3:1 on a real game), so the
Keep/Deny step is the filter, exactly as with the manual flow. Fixed-camera footage only
(the hoop-find assumes the rim doesn't move); on handheld/panning video, mark by hand
instead.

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

## Housekeeping (free disk, keep the data that matters)

A finished run leaves gigabytes of **regenerable** media in the workdir — the cut clips
(`review/`, `confirmed/`), the assembled `reel.mp4`, the merged phone-split `merged.mp4`,
roster thumbnails, the scan `cache/`, any `proxy.mp4` / `*.part`. All of it rebuilds from
the source video plus your timestamps, so `clean` deletes it to reclaim space. It **never**
touches the small, precious corpus that improves future runs: the central `dataset/`
(`manifest.jsonl` + labeled crop frames), any `labels.csv` ground truth, and
`benchmarks/results/`.

```bash
# dry run by DEFAULT — reports per-category bytes, deletes nothing
hoopclips clean --workdir out/

# actually delete the regenerable media (clips/reel/merged/cache/proxy/.part)
hoopclips clean --workdir out/ --delete

# ALSO remove the uploaded source video(s) — IRREVERSIBLE, opt-in (frees the most)
hoopclips clean --workdir out/ --delete --videos

# sweep every workdir under a parent dir
hoopclips clean --workdir games/ --all-workdirs --delete
```

`clean` defaults to a dry run because it removes large user data; pass `--delete` to commit.
It is idempotent (a second run frees nothing) and hard-refuses to remove anything named
`dataset`. This is the disk-level, cross-workdir counterpart to the web UI's reset button
(which clears a single workdir and likewise never touches `dataset/`).

## Player pick & per-player reels (research-honest)

Automatic "who scored" attribution is unsolved (research SOTA ≈ 4.6 %), so the machine does
what it *can* do on fixed-camera footage: `players` finds the distinct **moving clothing
colors** (frame differencing, pure stdlib) and saves cropped thumbnail evidence to
`out/players/`; you `pick` yours; `rank` scores each candidate event by that color's share
of motion and suggests a `confirm --keep` line. A color roster merges same-colored players
and rank is a presence hint, not attribution — the confirm step stays the precision filter.

`associate` extends this into a per-clip **clip → player(s)** record (`clip_players.json`)
that `assemble --player` filters on. There are two honest sources, and the README is careful
not to overstate either:

- **Presence hint (CV).** `associate` scores *every* roster color's motion share per clip; a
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
| `rim` | **visual, fully local**: scans a fixed rim region (`--rim x,y,w,h`, a one-time per-camera box) for the ball passing through — finds makes with no crowd noise (6/6 on the real demo game). Optional offline Ollama-VLM verify pass (`HOOPCLIPS_OLLAMA_URL`; `--no-verify` to skip). |
| `gemini` | Gemini video understanding finds made baskets; needs `GEMINI_API_KEY`. ⚠️ Use a **paid-tier** key for youth footage — the free tier may train on uploads. |
| `stub` | fixed events, for tests |

Rim-ROI computer vision (fixed-camera footage) and scorebug-OCR (livestream recordings) are
documented extension points — see `docs/ARCHITECTURE.md`.

## Limitations (honest, by design)

- It does **not** identify the player — you do, in the confirm step (that's minutes of work
  for a rec game, and it's the only approach that's actually reliable; see research in docs).
- `associate`'s per-clip player presence is a **CV hint** (motion share per roster color), so
  `assemble --player <color>` can include clips that merely *show* that color, and merges
  same-colored players. The exact path is a labeled timestamp (`--player jersey-23`); prefer
  it when your scorebook records who scored. Either way the confirm step still filters.
- Gemini detector: timestamps can drift on long videos (single-request demo implementation;
  production fix is 20–30-min chunking — documented in ARCHITECTURE.md). Recall on amateur
  footage is unbenchmarked — spot-check against the scorebook.
- Re-encode cutting is intentionally not lossless-fast; correctness over speed for short clips.

## Development

```bash
source .venv/bin/activate
pytest                     # BDD suite — features/ holds the .feature specs (or: make test)
python benchmarks/run.py   # accuracy + timing benchmark; appends to benchmarks/RESULTS.md
```

Docs: `docs/PLAN.md` (scope/milestones), `docs/ARCHITECTURE.md` (design + extension points),
`WORKLOG.md` (build journal with real test output).
