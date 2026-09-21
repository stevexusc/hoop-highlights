#!/usr/bin/env python3
"""Validate or score the backend-neutral player-spotlight benchmark.

Examples:
  python benchmarks/player_spotlight/run.py validate
  python benchmarks/player_spotlight/run.py score --predictions private/cotracker.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from hoopclips.spotlight_metrics import (  # noqa: E402
    BenchmarkError,
    score_predictions,
    validate_fixture,
)


def _load(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise BenchmarkError(f"cannot read {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "score"))
    parser.add_argument("--fixture", type=Path, default=HERE / "fixture.json")
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--require-frozen", action="store_true")
    args = parser.parse_args(argv)
    try:
        fixture = _load(args.fixture)
        errors = validate_fixture(fixture, require_frozen=args.require_frozen)
        if args.command == "validate":
            if errors:
                print("fixture is not ready:")
                for error in errors:
                    print(f"- {error}")
                return 1
            print(f"fixture valid: {len(fixture['clips'])} clips, status={fixture['status']}")
            return 0
        if errors:
            raise BenchmarkError(
                "fixture is not scoreable; run validate first: " + "; ".join(errors[:5])
            )
        if args.predictions is None:
            raise BenchmarkError("score requires --predictions")
        result = {
            "fixture_id": fixture["fixture_id"],
            "fixture_status": fixture["status"],
            "arm": _load(args.predictions).get("arm"),
        }
        payload = _load(args.predictions)
        result["metrics"] = score_predictions(payload.get("clips"))
        output = json.dumps(result, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(output)
            print(args.out)
        else:
            print(output, end="")
        return 0
    except BenchmarkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
