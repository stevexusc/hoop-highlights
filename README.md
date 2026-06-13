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

# 2. Cut padded candidate clips (default 3 s pre-roll, 2 s post-roll)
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

# detect+cut in one step:
hoopclips run --video game.mp4 --detector manual --timestamps makes.csv --workdir out/
```

## Large videos (real games are 100 MB – 5 GB)

No stage ever loads the whole file: `cut` input-seeks to each clip, and `--start/--end`
confine detection to a slice of a long game.

```bash
# only look at part of the game (seconds or mm:ss)
hoopclips detect --video game.mp4 --detector manual --timestamps makes.csv --workdir out/ --start 12:00 --end 24:00
```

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
pytest                     # BDD suite — features/ holds the .feature specs
python benchmarks/run.py   # accuracy + timing benchmark; appends to benchmarks/RESULTS.md
```

Docs: `docs/PLAN.md` (scope/milestones), `docs/ARCHITECTURE.md` (design + extension points),
`WORKLOG.md` (build journal with real test output).
