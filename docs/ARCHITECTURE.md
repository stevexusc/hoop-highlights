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
├── cli.py               # argparse CLI: detect | cut | confirm | assemble | run
├── events.py            # CandidateEvent dataclass + candidates.json (de)serialization
├── pipeline.py          # stage orchestration + workdir layout
├── ffmpeg.py            # ffmpeg/ffprobe discovery, probe, re-encode cut, concat
└── detectors/
    ├── __init__.py      # registry: get_detector(name), DetectorError types
    ├── manual.py        # CSV/JSON timestamp file → events (no ML deps)
    ├── stub.py          # deterministic events for tests
    └── gemini.py        # Gemini video-understanding detector, gated on GEMINI_API_KEY
```

## Workdir layout (pipeline state lives on disk, human-inspectable)

```
<workdir>/
├── candidates.json      # detect output: list of CandidateEvent
├── clips.json           # cut output: clip filename → event mapping
├── review/              # cut output: clip_001_t12.0.mp4 ... (all candidates)
└── confirmed/           # human-selected keepers (moved here by `confirm` or by hand)
```

The confirm step is intentionally a **file-move convention**: a human can review clips in
Finder/QuickLook and drag keepers to `confirmed/`, or use `hoopclips confirm --keep 1,3-5,7`
(indices, ranges, or `all`). `hoopclips status` reads the same workdir state and reports
progress plus the suggested next command.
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
- **audio** — fully automatic, ffmpeg-only (research: audio spikes are the cheapest
  detection signal). Extracts an RMS-loudness timeline (0.1 s windows, `astats`), flags
  groups of windows ≥ median + 12 dB, takes each group's loudest window as the event, and
  merges peaks closer than 8 s (the research's cooldown pattern). Over-generates on
  real footage by design — high recall, precision comes from the human confirm step.
- **gemini** — implements the research's "Gemini-only" pipeline shape: upload via File API,
  ask for made-basket timestamps as JSON, parse. Gated on `GEMINI_API_KEY`; raises
  `DetectorUnavailableError` with guidance otherwise. **Privacy (research finding): the free
  tier trains on uploads — use a paid-tier key for any youth footage.** Known weakness:
  timestamp drift on long videos → the report recommends 20–30-min chunking and a per-event
  verify pass; the demo implementation processes a single request and applies generous
  padding instead (documented limitation).

### Extension points (documented, not built — see PLAN.md scope)

- **rim-roi** — YOLO ball+rim + static rim ROI trigger for fixed-camera footage
  (research: real-game recall 0.97 / precision 0.44 → pair with a second-stage rim-crop
  classifier, e.g. trained on Basketball-51). Slots in as `detectors/rim_roi.py` returning
  the same `CandidateEvent` list; AGPL note: Ultralytics is AGPL-3.0.
- **scorebug-ocr** — ScoreSight (MIT) + ~30-line score-change wrapper for livestream
  recordings; score delta gives event type (+1/+2/+3) and team for free. Pad cuts ~12 s
  backwards (manual scorebugs lag the basket).

## ffmpeg strategy (research §C1, verified patterns)

- **Cut**: `ffmpeg -ss <start> -i <video> -t <dur> -c:v libx264 -preset veryfast -c:a aac`
  — re-encode for frame accuracy (stream copy snaps to keyframes and ruins short clips).
- **Concat**: concat demuxer with `-c copy` — lossless and safe because all clips were
  re-encoded with identical settings by the cut stage.
- Padding default: 8 s pre-roll / 4 s post-roll around the event timestamp (research: the
  play develops before the make; the celebration follows). Clamped to [0, duration]; events
  past the end of the video are skipped with a warning.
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
