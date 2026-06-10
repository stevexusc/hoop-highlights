# hoopclips — basketball player highlight generator (demo)

Cuts a highlight reel of one player's made baskets out of a full-game MP4.

Built on a key research finding (see `docs/`): no software — open-source or commercial —
reliably attributes a made basket to a *specific player* automatically. What works is
**AI/automation finds the candidate moments, a human spends a few minutes confirming which
ones show the target player**. hoopclips implements exactly that loop:

```
game.mp4 ──detect──▶ candidates.json ──cut──▶ review/*.mp4 ──(human confirms)──▶ confirmed/ ──assemble──▶ reel.mp4
```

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

# 2. Cut padded candidate clips (default 8 s pre-roll, 4 s post-roll)
hoopclips cut --video game.mp4 --workdir out/

# (or fully automatic, zero setup: audio-peak detection — crowd noise marks the moments)
hoopclips detect --video game.mp4 --detector audio --workdir out/

# 2.5 Check where you're up to at any point
hoopclips status --workdir out/

# 3. Confirm: review out/review/ in QuickLook; keep clips that show YOUR player
hoopclips confirm --workdir out/ --keep 1,3-5,7      # indices, ranges, or 'all'
#   ...or just drag keeper files to out/confirmed/

# 4. Assemble the reel (chronological order)
hoopclips assemble --workdir out/ --out reel.mp4

# detect+cut in one step:
hoopclips run --video game.mp4 --detector manual --timestamps makes.csv --workdir out/
```

`makes.csv` example:

```csv
time,note
04:12,layup left side
11:38,three top of key
15:02,fast break
```

## Detectors

| name | what it does |
|---|---|
| `manual` | timestamps from CSV/JSON — always works, no dependencies |
| `audio` | **fully automatic**: finds sustained loudness peaks (crowd cheers, buzzer) from the video's own audio via ffmpeg — no ML, no network. Over-generates by design; the confirm step filters. |
| `gemini` | Gemini video understanding finds made baskets; needs `GEMINI_API_KEY`. ⚠️ Use a **paid-tier** key for youth footage — the free tier may train on uploads. |
| `stub` | fixed events, for tests |

Rim-ROI computer vision (fixed-camera footage) and scorebug-OCR (livestream recordings) are
documented extension points — see `docs/ARCHITECTURE.md`.

## Limitations (honest, by design)

- It does **not** identify the player — you do, in the confirm step (that's minutes of work
  for a rec game, and it's the only approach that's actually reliable; see research in docs).
- Gemini detector: timestamps can drift on long videos (single-request demo implementation;
  production fix is 20–30-min chunking — documented in ARCHITECTURE.md). Recall on amateur
  footage is unbenchmarked — spot-check against the scorebook.
- Re-encode cutting is intentionally not lossless-fast; correctness over speed for short clips.

## Development

```bash
source .venv/bin/activate
pytest          # BDD suite — features/ holds the .feature specs
```

Docs: `docs/PLAN.md` (scope/milestones), `docs/ARCHITECTURE.md` (design + extension points),
`WORKLOG.md` (build journal with real test output).
