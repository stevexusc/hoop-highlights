# Benchmark results

Append-only — one row per `python benchmarks/run.py` run; full detail lands in
`results/<utc>-<sha>.json`. The first row is the hand-timed pre-change baseline
(measured before round 3, when the audio detector still decoded the video stream).

Real-video columns are on `demo/game_long.mp4` (524 MB, 1080p30, 6.9 min, not in git).

| when (UTC) | git | accuracy P/R/F1 | synth detect | players ok | real detect cold | real detect cached | real players | real rank | real cut | note |
|---|---|---|---|---|---|---|---|---|---|---|
| 2026-06-11 (hand-timed) | 5c2cb32^ | – | – | – | 11.55 s / 20 ev | n/a (no cache) | n/a | n/a | – | baseline: whole-file scan decoded the video stream (79.7 s CPU); audio-only decode measured at 1.40 s wall |
| 2026-06-11T12:59:56Z | 5c2cb32 | 1.0/1.0/1.0 | 0.11 s | yes | 1.7 s / 19 ev | 0.06 s | 5.18 s / 5 colors | 11.14 s | 4.31 s / 3 clips |  |
| 2026-06-11T16:59:06Z | 1517f21 | 1.0/1.0/1.0 | 0.11 s | yes | 1.6 s / 19 ev | 0.06 s | 6.07 s / 5 colors | 6.45 s | 4.21 s / 3 clips | round 4: rank 11.14→6.45 s (single-call pair extraction); players +0.9 s — now saves 3 thumbnails/color instead of 1 (10 extra full-res crops), evidence over speed |

## Detector accuracy vs human ground truth (real game)

The table above measures pipeline-stage *timing* plus accuracy on a *synthetic* burst
video. This section is the first **real-footage accuracy** measurement: each detector
scored against human labels.

**Truth set:** `demo/game_long.mp4` (524 MB, 1080p30, 6.9 min), **9 human-labeled makes**
captured via the web-app labeler (`out/labels.csv`, 2026-06-14). Match = detected event
within **±3.0 s** of a labeled make (greedy nearest); scorer at `/tmp/score.py` logic
(precision/recall/F1, drift, misses). Rim box `820,300,150,90` (one-time per-camera).

| date (UTC) | git | approach | recall | precision | F1 | misses | false alarms | cost | detect speed |
|---|---|---|---|---|---|---|---|---|---|
| 2026-06-14 | c5bcbb2 | rim (local, no verify) | **1.000** | 0.321 | 0.486 | 0/9 | 19 | $0 | 11 s (82 s CPU) |
| 2026-06-14 | c5bcbb2 | gemini whole-video detector | 0.333 | 0.600 | 0.429 | 6/9 | 2 | $0.077 | ~3 min (upload+infer) |
| 2026-06-14 | c5bcbb2 | rim → gemini-verify (3 frames) | **1.000** | 0.562 | 0.720 | 0/9 | 7 | $0.077 | 11 s + verify |
| 2026-06-14 | c5bcbb2 | rim → local-VLM verify (gemma4:e2b) | **1.000** | 0.321 | 0.486 | 0/9 | 19 | $0 | 11 s + 5.5 min verify |
| 2026-06-14 | c5bcbb2 | rim → local-VLM verify (qwen3-vl:8b), keep-all | **1.000** | 0.321 | 0.486 | 0/9 | 19 | $0 | 11 s + 25 min verify |
| 2026-06-14 | c5bcbb2 | rim → local-VLM verify (qwen3-vl:8b), verified-only | 0.556 | 0.625 | 0.588 | 4/9 | 3 | $0 | 11 s + 25 min verify |

**Findings:**
- **Local rim recall = 1.000** — caught every make at $0 in 11 s. (Supersedes the README's
  stale "6/6" claim; it's 9/9 against this fuller truth set.)
- **Gemini-as-detector under-recalls badly** (3/9): a single whole-video request drifts and
  misses on a 7-min game — the documented long-video limitation, confirmed empirically. It is
  also the slowest and the only paid option.
- **Gemini's value is the verify pass, not detection.** On the rim candidates it removed 12 of
  19 false positives (precision 0.32→0.56, F1 0.49→0.72) while keeping all 9 makes.
- **Local VLM, model swap gemma4:e2b → qwen3-vl:8b (latest Qwen VLM, 8B):** night-and-day on
  discrimination. `gemma4:e2b` (2B) verified **0/28** — answered "no" to every frame including
  textbook makes (ball cleanly through the net — see `results/verify_crop_t108.3.png`), a no-op
  filter. `qwen3-vl:8b` verified **8/28** with **precision 0.625** on its confirmations — it
  actually tells makes from misses (correct YES on the t=108.3 textbook make, correct NO on the
  t=34.1 false positive).
- **But qwen3-vl:8b is NOT a safe drop-in filter, and does NOT match gemini-verify.** Used as a
  hard filter (verified-only) its recall craters to **0.556** — it rejects 4 of 9 real makes
  (9.9 s, 64.8 s, 183.7 s, 395.1 s). Root cause is partly the rim spike preceding the clean
  ball-through-net instant (e.g. make at 9.9 s, rim fired 8.1 s — at 8.1 s the ball isn't through
  yet, so a single-frame "no" is *correct* for that frame), and partly single-frame asks being
  harder than gemini-verify's 3-frame multi-image call. gemini-verify keeps all 9 makes
  (recall 1.0) where local qwen drops 4.
- **Correct use of local-VLM verify = confidence *ranker*, not filter.** `local_vlm.verify_events`
  never drops by design (recall-first; the human confirm step filters). Keeping all 28 preserves
  recall 1.0; the `[verified]` tag (precision 0.625 with qwen3-vl) is a usable *sort/priority*
  hint for the confirm UI — show verified clips first — NOT an auto-drop signal.
- **Cost of going local on verify: speed.** qwen3-vl:8b took **~25 min** (~53 s/candidate, GPU)
  for one 7-min game vs gemini-verify's seconds at $0.077. To actually match gemini-verify
  offline: feed multi-frame context per ask, widen verify offsets to cover the rim-spike→make
  lag, and/or a larger/faster local VLM — or skip the VLM entirely and threshold-tune the rim
  detector to shed false positives (zero deps, stays in the stdlib runtime).
- **Caveats:** one game; the truth set has no labeled near-misses, so "precision" counts every
  genuine ball-at-rim non-make (miss/rebound) as a false alarm — these are real events the
  human confirm step is designed to filter, not detector noise.
