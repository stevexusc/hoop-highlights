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

## 2026-06-11 04:00 — M6: end-to-end demo + final verification

- E2E via the installed `hoopclips` CLI on a fresh 60 s synthetic game (640x360) with a
  scorebook CSV (4 events incl. mm:ss times). Real output:

  ```
  detected 4 candidate event(s)
  cut 4 candidate clip(s) into demo/out/review
  confirmed 3 clip(s) → demo/out/confirmed
  assembled 3 clip(s) → demo/reel.mp4
  reel duration (ffprobe): 24.023220 s   # 3 clips x (5s pre + 3s post) = 24 s ✓
  ```

  The unconfirmed clip (clip_002) correctly stayed in review/ — the human-confirm step
  works as the attribution filter.
- demo/makes.csv kept in git as a sample input; videos and out/ are gitignored.

- Final full suite run (real output):

  ```
  ============================= test session starts ==============================
  platform darwin -- Python 3.14.4, pytest-9.0.3, pluggy-1.6.0
  rootdir: /Users/stevex/work/demo/hoop-highlights
  configfile: pyproject.toml
  testpaths: tests
  plugins: bdd-8.1.0
  collected 11 items

  tests/step_defs/test_confirm_and_assemble.py ..                          [ 18%]
  tests/step_defs/test_detect_and_cut.py ....                              [ 54%]
  tests/step_defs/test_failure_paths.py .....                              [100%]

  ============================== 11 passed in 1.33s ==============================
  ```

- Docs reviewed against the build: PLAN/ARCHITECTURE/README match what was built; the only
  plan deviation (single green commit for M3–M5 instead of three) is recorded in the M3–M5
  entry. Extension points deliberately NOT built: rim-ROI CV detector, scorebug-OCR detector,
  Gemini chunking/verify-pass, reel polish (music/transitions) — all documented in
  ARCHITECTURE.md with research citations.

## Done

DONE criteria check: README ✓, docs/PLAN.md ✓, docs/ARCHITECTURE.md ✓, WORKLOG.md ✓ (this
file), 3 .feature files / 11 scenarios all passing ✓ (output above), CLI demonstrated
end-to-end on synthetic video via the manual detector ✓, clean local git history ✓, no
remote ✓.

## 2026-06-11 — Improvement round (user goal: "try your best to improve it")

Three improvements, BDD-first (red commit, then green):

1. **`audio` detector — first fully automatic detector, zero new deps.** Research basis:
   audio energy spikes are the cheapest automatic detection signal. ffmpeg `astats` RMS
   timeline (0.1 s windows) → peaks ≥ median + 12 dB → loudest window per group →
   8 s cooldown merge (research's dedupe pattern). Verified on a synthetic burst video:
   bursts at 7–8 s and 19–20 s detected at t=7.4 s and t=19.3 s (real output below).
2. **Confirm UX**: `--keep` now accepts ranges and `all` (e.g. `1,3-5,7`), parsed in
   pipeline with clear errors for malformed specs.
3. **`status` subcommand**: reads workdir state, reports candidates/review/confirmed
   counts and suggests the next command.

Live demo output (audio detector, fully automatic):

```
detected 2 candidate event(s)
cut 2 candidate clip(s) into demo/audio_out/review
  t=7.4s conf=1.00 audio peak -21.1 dB (median -51.5 dB)
  t=19.3s conf=1.00 audio peak -21.1 dB (median -51.5 dB)
```

Suite: 17 scenarios (was 11), red verified first (`6 failed, 11 passed`), then
`17 passed in 2.61s`. README + ARCHITECTURE updated to match.
