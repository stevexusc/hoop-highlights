"""hoopclips CLI. Exit codes: 0 success, 2 expected/input errors, 1 unexpected crashes."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from hoopclips import __version__, pipeline
from hoopclips.detectors import DetectorError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hoopclips",
        description="Basketball player highlight generator: detect → cut → confirm → assemble.",
    )
    parser.add_argument("--version", action="version", version=f"hoopclips {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect", help="find candidate made-basket events")
    detect.add_argument("--video", required=True, type=Path)
    detect.add_argument("--detector", default="manual")
    detect.add_argument("--timestamps", type=Path, help="CSV/JSON file for the manual detector")
    detect.add_argument("--workdir", required=True, type=Path)

    cut = sub.add_parser("cut", help="cut padded candidate clips into <workdir>/review/")
    cut.add_argument("--video", required=True, type=Path)
    cut.add_argument("--workdir", required=True, type=Path)
    cut.add_argument("--pre", type=float, default=8.0, help="pre-roll seconds (default 8)")
    cut.add_argument("--post", type=float, default=4.0, help="post-roll seconds (default 4)")

    confirm = sub.add_parser("confirm", help="move keeper clips to <workdir>/confirmed/")
    confirm.add_argument("--workdir", required=True, type=Path)
    confirm.add_argument("--keep", required=True,
                         help="clip indices, ranges, or 'all' — e.g. 1,3-5,7 or all")

    assemble = sub.add_parser("assemble", help="concat confirmed clips into the final reel")
    assemble.add_argument("--workdir", required=True, type=Path)
    assemble.add_argument("--out", required=True, type=Path)

    status = sub.add_parser("status", help="show pipeline progress and the next step")
    status.add_argument("--workdir", required=True, type=Path)

    run = sub.add_parser("run", help="detect + cut in one step")
    run.add_argument("--video", required=True, type=Path)
    run.add_argument("--detector", default="manual")
    run.add_argument("--timestamps", type=Path)
    run.add_argument("--workdir", required=True, type=Path)
    run.add_argument("--pre", type=float, default=8.0)
    run.add_argument("--post", type=float, default=4.0)

    return parser


def _detect_options(args: argparse.Namespace) -> dict:
    return {"timestamps": args.timestamps} if args.timestamps else {}


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "detect":
            events = pipeline.detect(args.video, args.detector, args.workdir, **_detect_options(args))
            print(f"detected {len(events)} candidate event(s) → {args.workdir / 'candidates.json'}")
        elif args.command == "cut":
            pipeline.cut(args.video, args.workdir, pre=args.pre, post=args.post)
        elif args.command == "confirm":
            pipeline.confirm(args.workdir, args.keep)
        elif args.command == "assemble":
            pipeline.assemble(args.workdir, args.out)
        elif args.command == "status":
            pipeline.status(args.workdir)
        elif args.command == "run":
            events = pipeline.detect(args.video, args.detector, args.workdir, **_detect_options(args))
            print(f"detected {len(events)} candidate event(s)")
            pipeline.cut(args.video, args.workdir, pre=args.pre, post=args.post)
            print(f"next: review {args.workdir / 'review'} and run "
                  f"'hoopclips confirm --workdir {args.workdir} --keep ...'")
        return 0
    except (pipeline.PipelineError, DetectorError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected crash path
        print(f"unexpected error: {exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
