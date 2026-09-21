# Player spotlight benchmark

This directory freezes the decision criteria before a tracker is selected. It does not
install a model or treat reputation as evidence.

`fixture.json` is intentionally still `draft`: 36 clips are prepared from the 2026-07-26
game and a separate 2026-07-19 source is available, but at least 14 diverse target-visible
windows still need selection. The gate then requires all 50 reviewed clips and a 25% blind
holdout. Private videos, boxes, crops, embeddings, and
arm outputs belong under `private/`, which is ignored. Aggregate result JSON may be copied
to `results/` after review.

Each fixture clip must provide:

- a unique id, local asset reference, game id, split, inclusion reason;
- all difficulty labels checked by `validate_fixture`;
- target center/box annotations every fifth frame plus crossings, disappearances, and
  reappearances;
- second-review status for hard clips.

Each prediction file has an `arm` and a `clips` list. Per clip, record status, annotated
frames, identity-switch flag, wrong-person spans, corrections, setup/processing time,
memory, reacquisition, clean-install result, and model/license manifest. See
`predictions.example.json` for the transport shape.

Run:

```bash
python benchmarks/player_spotlight/run.py validate
python benchmarks/player_spotlight/run.py validate --require-frozen
python benchmarks/player_spotlight/run.py score \
  --predictions benchmarks/player_spotlight/private/cotracker.json \
  --out benchmarks/player_spotlight/private/cotracker-scored.json
```

The score gate matches the implementation plan: at least 95% visible-frame marker
success, no more than 2% clips with an identity switch, no more than 1% catastrophic
exports, no more than one correction per ten clips, p95 processing no more than 10
seconds per clip, no crashes/OOM, and a reproducible clean install.
