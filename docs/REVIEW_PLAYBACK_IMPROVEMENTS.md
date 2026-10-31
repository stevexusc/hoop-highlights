# Review playback improvements — 2026-10-31

## Changes

- Appearance matching is optional and defaults off for both manual and automatic
  uploads. Enable “Match player appearances (optional, slow)” before processing
  when appearance suggestions are wanted. Enabled matching reports its own phase
  and advances after each sampled frame; matching accuracy is unchanged.
- Grid cards no longer attach hundreds of video sources or preload metadata.
  Press Play clip to load a card. Starting another card releases the previous
  card's source and decoder. Re-rendering after saving explicitly releases media.
  This trades automatic grid previews for bounded media resource use.
- Review navigation pauses and clears the old video before loading the next one.
  Interrupted play promises are handled. Arrow-right skips without making a
  decision; it preserves any existing decision and does not create a negative
  training sample. The keyboard hint now states this explicitly.

## Evidence and verification

The original playback failure was not reproduced in Chrome: browser control was
unavailable. Sample video endpoints returned HTTP 206, and a confirmed clip decoded
successfully. The old grid eagerly attached 715 sources and recreated them after
saving without explicit teardown. Resource exhaustion is a likely cause, not a
confirmed browser error diagnosis.

Tests cover 715 sequential grid plays with at most one active source, rapid skips
and interrupted play without changing review decisions, matching default-off and
opt-in behavior, per-sample appearance progress, and saved clip range requests.

Validation: full suite 371 passed; focused UI/matching/web suite 65 passed.
Live server restarted only while idle. All clip metadata, decisions, and reel state
matched the pre-restart snapshot; only the in-memory source filename became null
on restart (existing startup behavior). Counts: 14 confirmed, 296 unavailable,
405 pending. No source media or saved picks were edited.

## Manual acceptance check

1. Save pending picks, then reload http://127.0.0.1:8765/.
2. Play several grid cards; only the selected card should load.
3. Open Play-all review; press right-arrow rapidly, then let a clip play.
4. Return to skipped clips; they should have no new review decision.
5. Save a small set of decisions and verify remaining and confirmed clips play.
6. On the next upload, leave appearance matching off for the faster default;
   opt in to verify the separate matching progress stage when desired.

These fixes are on shot-accuracy. The separate, unfinished main integration
worktree must incorporate this commit before main is published.
