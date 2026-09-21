"""hoopclips CLI. Exit codes: 0 success, 2 expected/input errors, 1 unexpected crashes."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from hoopclips import __version__, doctor, pipeline, player_identity, source
from hoopclips.detectors import DetectorError
from hoopclips.events import parse_timecode


_VIDEO_HELP = (
    "input video; pass several paths (or repeat --video) when the phone split the "
    "recording — they are merged into <workdir>/merged.mp4 before any processing"
)


def _add_video_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--video", required=True, type=Path, action="extend",
                        nargs="+", help=_VIDEO_HELP)


def _add_detect_arguments(parser: argparse.ArgumentParser) -> None:
    _add_video_argument(parser)
    parser.add_argument("--detector", default="manual")
    parser.add_argument("--timestamps", type=Path, help="CSV/JSON file for the manual detector")
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--start", help="only detect from this time (seconds or mm:ss)")
    parser.add_argument("--end", help="only detect up to this time (seconds or mm:ss)")
    parser.add_argument(
        "--rim", metavar="X,Y,W,H",
        help="rim region for the rim detector: x,y,w,h in pixels "
             "(e.g. 820,250,140,110 — open a frame in an image viewer to find the box)",
    )
    parser.add_argument(
        "--segment-seconds", type=float, default=600.0,
        help="scan segment length in seconds for segmented detectors (default 600)",
    )
    parser.add_argument(
        "--no-verify", action="store_true",
        help="skip the per-event verify pass (rim: candidates are not confirmed "
             "by the local vision model)",
    )
    parser.add_argument(
        "--no-passthrough", dest="passthrough", action="store_false", default=True,
        help="skip the pure-CV pass-through filter (rim: keep every spike, including "
             "clanks whose ball never travels below the rim line)",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hoopclips",
        description="Basketball player highlight generator: detect → cut → confirm → assemble "
                    "(per-player: players → associate → assemble --player).",
    )
    parser.add_argument("--version", action="version", version=f"hoopclips {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect", help="find candidate made-basket events")
    _add_detect_arguments(detect)

    cut = sub.add_parser("cut", help="cut padded candidate clips into <workdir>/review/")
    _add_video_argument(cut)
    cut.add_argument("--workdir", required=True, type=Path)
    cut.add_argument("--pre", type=float, default=4.0, help="pre-roll seconds (default 4)")
    cut.add_argument("--post", type=float, default=4.0, help="post-roll seconds (default 4)")

    confirm = sub.add_parser("confirm", help="move keeper clips to <workdir>/confirmed/")
    confirm.add_argument("--workdir", required=True, type=Path)
    confirm.add_argument("--keep", default="",
                         help="clip indices, ranges, or 'all' — e.g. 1,3-5,7 or all")
    confirm.add_argument("--deny", default="",
                         help="explicitly reviewed non-makes; unreviewed clips are excluded from training")
    confirm.add_argument("--no-dataset", action="store_true",
                         help="skip automatic dataset capture after confirming")
    confirm.add_argument("--dataset", type=Path, default=None,
                         help="dataset root directory (default: $HOOPCLIPS_DATASET or dataset/)")
    confirm.add_argument("--venue", default=None,
                         help="optional venue label written into each manifest row")
    confirm.add_argument(
        "--primary-player-name", default=None,
        help="optional one-time display name for the project p00 Primary player",
    )

    assemble = sub.add_parser("assemble", help="concat confirmed clips into the final reel")
    assemble.add_argument("--workdir", required=True, type=Path)
    assemble.add_argument("--out", required=True, type=Path)
    assemble.add_argument(
        "--player", default=None,
        help="only clips resolved to this scorer (p00..p05, Primary name, or imported "
             "label), with motion/color hints as a compatibility fallback. Default: all.",
    )

    status = sub.add_parser("status", help="show pipeline progress and the next step")
    status.add_argument("--workdir", required=True, type=Path)

    doctor_cmd = sub.add_parser(
        "doctor", help="check your setup: ffmpeg/ffprobe and free disk space — run this first"
    )
    doctor_cmd.add_argument("--workdir", type=Path, default=None,
                            help="where clips will be written — disk space is checked "
                                 "there (default: the current directory)")

    players = sub.add_parser(
        "players", help="scan coarse moving-color regions → non-identity hints + thumbnails"
    )
    _add_video_argument(players)
    players.add_argument("--workdir", required=True, type=Path)

    pick = sub.add_parser("pick", help="pick whose highlights to produce (roster id or color)")
    pick.add_argument("--workdir", required=True, type=Path)
    pick.add_argument("--player", required=True, help="motion hint id (c01) or color (red)")
    pick.add_argument("--name", help="optional display name for the picked player")

    rank = sub.add_parser("rank", help="rank candidate events by the picked player's presence")
    _add_video_argument(rank)
    rank.add_argument("--workdir", required=True, type=Path)

    associate = sub.add_parser(
        "associate",
        help="score every roster color per event → clip→player(s) presence in clip_players.json",
    )
    _add_video_argument(associate)
    associate.add_argument("--workdir", required=True, type=Path)

    learn_player = sub.add_parser(
        "learn-player",
        help="create a reusable local Player 1 profile from reviewed crops",
    )
    learn_player.add_argument("--profile", required=True, type=Path)
    learn_player.add_argument("--name", default="Player 1")
    learn_player.add_argument(
        "--reference", required=True, action="append", type=Path,
        help="approved tight player crop; repeat for multiple views",
    )
    learn_player.add_argument(
        "--hard-negative", action="append", type=Path, default=[],
        help="a previously misidentified player crop; repeat as corrections accumulate",
    )

    match_player = sub.add_parser(
        "match-player",
        help="suggest Player 1 in every candidate clip using a reviewed local profile",
    )
    _add_video_argument(match_player)
    match_player.add_argument("--workdir", required=True, type=Path)
    match_player.add_argument("--profile", required=True, type=Path)

    review = sub.add_parser("review", help="render <workdir>/review.html — all clips on one page")
    review.add_argument("--workdir", required=True, type=Path)

    verify = sub.add_parser("verify", help="Gemini per-candidate check — keep only confirmed makes")
    _add_video_argument(verify)
    verify.add_argument("--workdir", required=True, type=Path)
    verify.add_argument("--frames", type=int, default=3, help="frames sampled per candidate (default 3)")

    run = sub.add_parser("run", help="detect + cut in one step")
    _add_detect_arguments(run)
    run.add_argument("--pre", type=float, default=4.0)
    run.add_argument("--post", type=float, default=4.0)

    serve = sub.add_parser("serve", help="launch the local web UI over the pipeline")
    serve.add_argument("--workdir", required=True, type=Path)
    serve.add_argument("--host", default="127.0.0.1", help="bind host (default localhost)")
    serve.add_argument("--port", type=int, default=8765, help="bind port (default 8765)")
    serve.add_argument("--no-browser", action="store_true", help="don't auto-open a browser")

    return parser


def _detect_options(args: argparse.Namespace) -> dict:
    options: dict = {}
    if args.timestamps:
        options["timestamps"] = args.timestamps
    if args.start is not None:
        options["start"] = parse_timecode(args.start)
    if args.end is not None:
        options["end"] = parse_timecode(args.end)
    if getattr(args, "rim", None):
        options["rim"] = args.rim
    if getattr(args, "segment_seconds", None) is not None:
        options["segment_seconds"] = args.segment_seconds
    if getattr(args, "no_verify", False):
        options["verify"] = False
    options["passthrough"] = getattr(args, "passthrough", True)
    return options


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            return doctor.run(args.workdir)
        # phone-split recordings: collapse a --video list into one working file
        if getattr(args, "video", None):
            args.video = source.resolve(args.video, args.workdir)
        if args.command == "detect":
            events = pipeline.detect(args.video, args.detector, args.workdir, **_detect_options(args))
            print(f"detected {len(events)} candidate event(s) → {args.workdir / 'candidates.json'}")
        elif args.command == "cut":
            pipeline.cut(args.video, args.workdir, pre=args.pre, post=args.post)
        elif args.command == "confirm":
            pipeline.confirm(
                args.workdir, args.keep,
                deny_spec=args.deny,
                capture_dataset=not args.no_dataset,
                dataset_root=args.dataset,
                venue=args.venue,
                primary_player_name=args.primary_player_name,
            )
        elif args.command == "assemble":
            pipeline.assemble(args.workdir, args.out, player=args.player)
        elif args.command == "status":
            pipeline.status(args.workdir)
        elif args.command == "players":
            pipeline.players_scan(args.video, args.workdir)
        elif args.command == "pick":
            pipeline.pick(args.workdir, args.player, name=args.name)
        elif args.command == "rank":
            pipeline.rank(args.video, args.workdir)
        elif args.command == "associate":
            pipeline.associate(args.video, args.workdir)
        elif args.command == "learn-player":
            profile = player_identity.create_profile(
                args.profile, args.name, args.reference,
                hard_negatives=args.hard_negative,
            )
            print(
                f"learned {len(profile['references'])} approved view(s) and "
                f"{len(profile['hard_negatives'])} hard negative(s) → "
                f"{args.profile / player_identity.PROFILE_FILENAME}"
            )
        elif args.command == "match-player":
            pipeline.match_primary_player(args.video, args.workdir, args.profile)
        elif args.command == "review":
            pipeline.review(args.workdir)
        elif args.command == "verify":
            pipeline.verify(args.video, args.workdir, frames=args.frames)
        elif args.command == "run":
            events = pipeline.detect(args.video, args.detector, args.workdir, **_detect_options(args))
            print(f"detected {len(events)} candidate event(s)")
            pipeline.cut(args.video, args.workdir, pre=args.pre, post=args.post)
            print(f"next: review {args.workdir / 'review'} and run "
                  f"'hoopclips confirm --workdir {args.workdir} --keep ...'")
        elif args.command == "serve":
            from hoopclips.webapp import serve as serve_app

            serve_app(args.workdir, host=args.host, port=args.port,
                      open_browser=not args.no_browser)
        return 0
    except (pipeline.PipelineError, DetectorError, source.SourceError,
            doctor.DiskSpaceError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected crash path
        print(f"unexpected error: {exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
