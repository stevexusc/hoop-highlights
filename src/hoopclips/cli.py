"""hoopclips CLI. Exit codes: 0 success, 2 expected/input errors, 1 unexpected crashes."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from hoopclips import __version__, cleanup, doctor, pipeline, source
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
    parser.add_argument(
        "--classical-verify", dest="classical", action="store_true", default=False,
        help="OPT-IN: add the pure-stdlib classical orange-ball make/non_make re-score "
             "(rim only; IDEA-035 — no ML deps, no network). Re-scores each candidate's "
             "confidence/note; off by default",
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
    cut.add_argument("--pre", type=float, default=None,
                     help="pre-roll seconds (default: by detector — rim 3, manual 4)")
    cut.add_argument("--post", type=float, default=None,
                     help="post-roll seconds (default: by detector — rim 2, manual 1)")

    confirm = sub.add_parser("confirm", help="move keeper clips to <workdir>/confirmed/")
    confirm.add_argument("--workdir", required=True, type=Path)
    confirm.add_argument("--keep", default="",
                         help="counted-keeper clip indices, ranges, or 'all' — e.g. "
                              "1,3-5,7 or all (these become the reel + counted makes)")
    confirm.add_argument("--uncounted", default="",
                         help="indices/ranges of real-looking makes that DON'T count "
                              "(pre-game/warmup); moved to <workdir>/uncounted/ — kept out "
                              "of the reel and captured as make+counted:false, never non_make")
    confirm.add_argument("--no-dataset", action="store_true",
                         help="skip automatic dataset capture after confirming")
    confirm.add_argument("--dataset", type=Path, default=None,
                         help="dataset root directory (default: $HOOPCLIPS_DATASET or dataset/)")
    confirm.add_argument("--venue", default=None,
                         help="optional venue label written into each manifest row")

    assemble = sub.add_parser("assemble", help="concat confirmed clips into the final reel")
    assemble.add_argument("--workdir", required=True, type=Path)
    assemble.add_argument("--out", required=True, type=Path)
    assemble.add_argument(
        "--player", default=None,
        help="only this player's associated clips (roster id, color, name, or attributed "
             "label); needs clip_players.json from `associate`. Default: all confirmed.",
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
        "players", help="scan for distinct moving player colors → roster + thumbnails"
    )
    _add_video_argument(players)
    players.add_argument("--workdir", required=True, type=Path)

    pick = sub.add_parser("pick", help="pick whose highlights to produce (roster id or color)")
    pick.add_argument("--workdir", required=True, type=Path)
    pick.add_argument("--player", required=True, help="roster id (p01) or color (red)")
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

    review = sub.add_parser("review", help="render <workdir>/review.html — all clips on one page")
    review.add_argument("--workdir", required=True, type=Path)

    verify = sub.add_parser("verify", help="Gemini per-candidate check — keep only confirmed makes")
    _add_video_argument(verify)
    verify.add_argument("--workdir", required=True, type=Path)
    verify.add_argument("--frames", type=int, default=3, help="frames sampled per candidate (default 3)")

    run = sub.add_parser("run", help="detect + cut in one step")
    _add_detect_arguments(run)
    run.add_argument("--pre", type=float, default=None,
                     help="pre-roll seconds (default: by detector — rim 3, manual 4)")
    run.add_argument("--post", type=float, default=None,
                     help="post-roll seconds (default: by detector — rim 2, manual 1)")

    serve = sub.add_parser("serve", help="launch the local web UI over the pipeline")
    serve.add_argument("--workdir", required=True, type=Path)
    serve.add_argument("--host", default="127.0.0.1", help="bind host (default localhost)")
    serve.add_argument("--port", type=int, default=8765, help="bind port (default 8765)")
    serve.add_argument("--no-browser", action="store_true", help="don't auto-open a browser")

    clean = sub.add_parser(
        "clean",
        help="free disk: delete regenerable clips/reel/cache — keeps the training dataset",
    )
    clean.add_argument("--workdir", type=Path, default=Path("out"),
                       help="workdir to clean (default: out)")
    clean.add_argument("--delete", action="store_true",
                       help="actually delete (default is a dry run that only reports)")
    clean.add_argument("--videos", action="store_true",
                       help="ALSO remove the uploaded source video(s) — IRREVERSIBLE, opt-in")
    clean.add_argument("--all-workdirs", action="store_true",
                       help="clean every workdir found under --workdir, not just --workdir itself")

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
    options["classical"] = getattr(args, "classical", False)
    return options


def _resolve_padding(pre: float | None, post: float | None,
                     source: str | None) -> tuple[float, float]:
    """Pick (pre, post) for a cut, honouring explicit --pre/--post over the per-source default.

    *source* is the detector that produced the candidates (rim → auto 3/2, else manual 4/1).
    An explicitly supplied --pre or --post wins per-axis; the unset axis falls back to the
    source default. With neither flag set the call is the sanctioned caller-side per-source
    split (see pipeline.padding_for_source) — not a dict inside cut().
    """
    default_pre, default_post = pipeline.padding_for_source(source)
    return (default_pre if pre is None else pre,
            default_post if post is None else post)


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
            # standalone cut has no --detector: read the source the detect stage stamped
            # onto candidates.json so rim candidates still get the tight 3/2 auto padding.
            pre, post = _resolve_padding(args.pre, args.post,
                                         pipeline.candidates_source(args.workdir))
            pipeline.cut(args.video, args.workdir, pre=pre, post=post)
        elif args.command == "confirm":
            if not args.keep.strip() and not args.uncounted.strip():
                raise pipeline.PipelineError(
                    "nothing to confirm — pass --keep (counted makes) and/or "
                    "--uncounted (pre-game/warmup makes)"
                )
            pipeline.confirm(
                args.workdir, args.keep,
                uncounted_spec=args.uncounted,
                capture_dataset=not args.no_dataset,
                dataset_root=args.dataset,
                venue=args.venue,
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
        elif args.command == "review":
            pipeline.review(args.workdir)
        elif args.command == "verify":
            pipeline.verify(args.video, args.workdir, frames=args.frames)
        elif args.command == "run":
            events = pipeline.detect(args.video, args.detector, args.workdir, **_detect_options(args))
            print(f"detected {len(events)} candidate event(s)")
            # run knows the detector directly → rim gets auto 3/2, manual/other gets 4/1.
            pre, post = _resolve_padding(args.pre, args.post, args.detector)
            pipeline.cut(args.video, args.workdir, pre=pre, post=post)
            print(f"next: review {args.workdir / 'review'} and run "
                  f"'hoopclips confirm --workdir {args.workdir} --keep ...'")
        elif args.command == "serve":
            from hoopclips.webapp import serve as serve_app

            serve_app(args.workdir, host=args.host, port=args.port,
                      open_browser=not args.no_browser)
        elif args.command == "clean":
            cleanup.clean(
                args.workdir,
                delete=args.delete,
                include_videos=args.videos,
                all_workdirs=args.all_workdirs,
            )
        return 0
    except (pipeline.PipelineError, DetectorError, source.SourceError,
            doctor.DiskSpaceError, cleanup.CleanupError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected crash path
        print(f"unexpected error: {exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
