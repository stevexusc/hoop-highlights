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
