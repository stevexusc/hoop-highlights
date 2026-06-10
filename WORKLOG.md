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
