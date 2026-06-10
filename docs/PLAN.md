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
