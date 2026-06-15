"""Per-source clip padding (IDEA-026): auto/rim events cut 3 s pre / 2 s post, manual
marks keep 4 s pre / 1 s post.

The split is a flat 2-way decision the CALLER makes (CLI + webapp worker) and passes to
``pipeline.cut`` as pre/post args — there is NO per-detector dict inside cut() (IDEA-017
rejected that). ``pipeline.cut``'s own defaults stay the manual 4/1. These tests pin both
the helper and the three call sites (CLI ``cut``, CLI ``run``, the webapp worker), plus the
explicit-flag override.
"""
from __future__ import annotations

import json

from hoopclips import pipeline
from hoopclips.events import CandidateEvent, save_events


# t=6.0 in the 12 s game_video keeps every padding window inside the clip (no [0,dur]
# clamping): 6−4=2, 6+2=8, 6−3=3, 6+1=7 are all within [0, 12].
EVENT_T = 6.0


def _clips_meta(workdir) -> list[dict]:
    return json.loads((workdir / "clips.json").read_text())["clips"]


# --- helpers -----------------------------------------------------------------

def test_padding_for_source_splits_auto_vs_manual():
    assert pipeline.padding_for_source("rim") == (3.0, 2.0)
    assert pipeline.padding_for_source("manual") == (4.0, 1.0)
    assert pipeline.padding_for_source("gemini") == (4.0, 1.0)
    assert pipeline.padding_for_source("stub") == (4.0, 1.0)
    assert pipeline.padding_for_source(None) == (4.0, 1.0)


def test_cut_defaults_stay_manual():
    """The guardrail: cut()'s own defaults must remain the manual 4/1 — the per-source
    difference lives in the caller, not in cut()."""
    assert pipeline.AUTO_PADDING == (3.0, 2.0)
    assert pipeline.MANUAL_PADDING == (4.0, 1.0)


def test_candidates_source_reads_first_event(tmp_path):
    save_events([CandidateEvent(t=1.0, source="rim")], tmp_path / "candidates.json")
    assert pipeline.candidates_source(tmp_path) == "rim"


def test_candidates_source_none_without_candidates(tmp_path):
    assert pipeline.candidates_source(tmp_path) is None


# --- CLI: standalone `cut` picks padding from the candidates' source ---------

def test_cli_cut_rim_source_uses_auto_padding(game_video, ctx, invoke):
    """A rim-sourced candidates.json → standalone `cut` (no --detector flag) uses 3/2."""
    save_events([CandidateEvent(t=EVENT_T, source="rim")], ctx["workdir"] / "candidates.json")
    code, _, err = invoke(["cut", "--video", game_video, "--workdir", ctx["workdir"]])
    assert code == 0, err
    entry = _clips_meta(ctx["workdir"])[0]
    assert (entry["pre"], entry["post"]) == (3.0, 2.0)
    assert entry["start"] == EVENT_T - 3.0


def test_cli_cut_manual_source_uses_manual_padding(game_video, ctx, invoke):
    save_events([CandidateEvent(t=EVENT_T, source="manual")], ctx["workdir"] / "candidates.json")
    code, _, err = invoke(["cut", "--video", game_video, "--workdir", ctx["workdir"]])
    assert code == 0, err
    entry = _clips_meta(ctx["workdir"])[0]
    assert (entry["pre"], entry["post"]) == (4.0, 1.0)
    assert entry["start"] == EVENT_T - 4.0


def test_cli_cut_explicit_flags_override_source(game_video, ctx, invoke):
    """An explicit --pre/--post beats the per-source default even for rim candidates."""
    save_events([CandidateEvent(t=EVENT_T, source="rim")], ctx["workdir"] / "candidates.json")
    code, _, err = invoke(
        ["cut", "--video", game_video, "--workdir", ctx["workdir"], "--pre", "5", "--post", "0.5"]
    )
    assert code == 0, err
    entry = _clips_meta(ctx["workdir"])[0]
    assert (entry["pre"], entry["post"]) == (5.0, 0.5)


# --- CLI: `run` picks padding from the --detector directly -------------------

def test_cli_run_rim_detector_uses_auto_padding(rim_make_video, rim_fixture_spec, ctx, invoke):
    code, out, err = invoke([
        "run", "--video", rim_make_video, "--detector", "rim",
        "--rim", rim_fixture_spec, "--workdir", ctx["workdir"], "--no-verify",
    ])
    assert code == 0, err + out
    for entry in _clips_meta(ctx["workdir"]):
        assert (entry["pre"], entry["post"]) == (3.0, 2.0)


def test_cli_run_manual_detector_uses_manual_padding(game_video, ctx, invoke):
    timestamps = ctx["workdir"] / "makes.csv"
    timestamps.write_text(f"{EVENT_T}\n")
    code, out, err = invoke([
        "run", "--video", game_video, "--detector", "manual",
        "--timestamps", timestamps, "--workdir", ctx["workdir"],
    ])
    assert code == 0, err + out
    entry = _clips_meta(ctx["workdir"])[0]
    assert (entry["pre"], entry["post"]) == (4.0, 1.0)


# --- webapp worker: padding chosen by detector_name --------------------------

def test_webapp_worker_rim_uses_auto_padding(rim_make_video, rim_fixture_spec, tmp_path):
    from hoopclips.webapp.server import AppState, _run_detect_pipeline

    workdir = tmp_path / "wd"
    workdir.mkdir()
    state = AppState(workdir=workdir)
    _run_detect_pipeline(state, rim_make_video, "rim", rim=rim_fixture_spec, verify=False)
    for entry in _clips_meta(workdir):
        assert (entry["pre"], entry["post"]) == (3.0, 2.0)


def test_webapp_worker_manual_uses_manual_padding(game_video, tmp_path):
    from hoopclips.webapp.server import AppState, _run_detect_pipeline

    workdir = tmp_path / "wd"
    workdir.mkdir()
    timestamps = workdir / "makes.csv"
    timestamps.write_text(f"{EVENT_T}\n")
    state = AppState(workdir=workdir)
    _run_detect_pipeline(state, game_video, "manual", timestamps=timestamps)
    entry = _clips_meta(workdir)[0]
    assert (entry["pre"], entry["post"]) == (4.0, 1.0)
