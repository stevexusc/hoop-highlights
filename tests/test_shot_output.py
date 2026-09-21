"""Exercise the same media-integrity command used for the full-game audit."""
import json
from pathlib import Path
import subprocess
import sys

from hoopclips import ffmpeg, pipeline
from hoopclips.events import CandidateEvent, save_events


def test_output_verifier_checks_encoded_media_and_rejects_wrong_anchor(game_video, tmp_path):
    event = CandidateEvent(3, source="rim", crossing_t=5, verification_status="verified_make",
                           source_part=0, proposal_id="basket")
    save_events([event], tmp_path / "candidates.json")
    pipeline.cut(game_video, tmp_path, pre=2, post=2)
    (tmp_path / "source_parts.json").write_text(json.dumps({"parts": [{
        "offset": 0, "duration": ffmpeg.probe_duration(game_video),
    }]}))
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools/verify_shot_output.py"),
               "--workdir", str(tmp_path)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["clip_count"] == 1
    manifest_path = tmp_path / "clips.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["clips"][0]["anchor_t"] = 3
    manifest_path.write_text(json.dumps(manifest))
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout)["errors"] == [{"index": 1, "error": "incorrect cutting anchor"}]
