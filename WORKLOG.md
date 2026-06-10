# WORKLOG — hoopclips

Build journal. Newest entries at the bottom. Real command output only — no theoretical results.

## 2026-06-11 03:41 — kickoff (scheduled overnight task)

- Fired as scheduled (3:40am local). Toolchain verified: ffmpeg + ffprobe (homebrew), Python 3.14.4.
- Research report present at `claude_knowledge/investigation/basketball-highlight-generation/REPORT.md`;
  its content was authored in the same session that scheduled this task, so it is already in
  working context — no re-read needed. Key constraints carried over: human-confirm shape,
  pluggable detectors, ffmpeg re-encode cut + concat demuxer, Gemini privacy caveat.
- Created project skeleton, `git init` (local only, no remote).

## 2026-06-11 03:44 — M1: plan docs written before code

- docs/PLAN.md (scope, detector table, milestones M1–M6), docs/ARCHITECTURE.md (module layout,
  workdir layout, plugin contract, ffmpeg strategy, decisions log), README.md.
- Decision: argparse over click — keeps runtime deps stdlib-only; only test deps get installed.
- Decision: confirm step = filesystem convention (review/ → confirmed/) + a thin `confirm`
  subcommand; no UI built. Rationale in ARCHITECTURE.md.

## 2026-06-11 03:48 — M2: BDD red

- venv + pytest 9.0.3 / pytest-bdd 8.1.0 pinned in requirements.txt; `pip install -e .`.
- 3 feature files (11 scenarios): detect_and_cut (4), confirm_and_assemble (2), failure_paths (5).
- Step defs shared in tests/step_defs/conftest.py; CLI exercised in-process via cli.main(argv).
- Synthetic 12 s fixture video (testsrc+sine) generated per session; ffmpeg-free scenarios use a
  placeholder file so input-validation paths run even without ffmpeg.
- Red verified against stub package: `11 failed in 0.45s` — failures are NotImplementedError
  from the stubs, i.e. behavioral red, not collection errors.

## 2026-06-11 03:56 — M3–M5: implementation green

- Implemented events model (frozen dataclass + candidates.json v1 + mm:ss/h:mm:ss timecode
  parser), ffmpeg helpers (env-overridable binary discovery, probe, re-encode cut, concat
  demuxer), detector registry (manual CSV/JSON, stub, gemini gated on GEMINI_API_KEY with
  the paid-tier privacy warning), pipeline stages, argparse CLI (exit codes 0/2/1).
- Deviation from strict per-feature red-green: all three features went green in one
  implementation pass (the modules are interdependent — cut/confirm/assemble share ffmpeg
  + workdir conventions), so M3/M4/M5 are one commit rather than three. Red was verified
  for all 11 scenarios beforehand (see M2 entry).
- Suite result (full, real output): `11 passed in 1.30s` on first complete run.
