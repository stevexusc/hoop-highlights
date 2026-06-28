"""Classical orange-ball make/non_make verify pass — pure stdlib + ffmpeg, no ML deps.

What it is
----------
An OPTIONAL second-stage classifier that re-scores rim candidates as make vs non_make,
mirroring the local_vlm / passthrough verify passes but with **zero runtime dependencies**
(no numpy/sklearn/torch — just ffmpeg crop→PPM and integer arithmetic). It is OFF by
default; opt in with the ``classical`` detect option (CLI ``--classical-verify``).

Why it exists (IDEA-034 POC → IDEA-035)
---------------------------------------
IDEA-034's POC reported a 4-feature orange-pixel classifier at ROC-AUC 0.84 — beating a
frozen DINOv2 probe (0.72) and a LoRA-ViT (0.66) — with zero new runtime deps. IDEA-035
ports that to a real, deployable stdlib verify pass. See docs/ARCHITECTURE.md "Classical
make verify".

The signal — and the honest caveat about timing (READ THIS)
------------------------------------------------------------
We sample frames over a window AFTER the event and count orange ball pixels in the rim
ROI, split into a rim band (top) and a below-rim band (bottom, the net region). The rim
spike LEADS the make by ~0.9 s (rim.py), so the make moment is somewhere after the event.

CRUCIAL deployment fact: this pass runs on RIM CANDIDATES, whose ``t`` is the rim-arrival
SPIKE — not the manual-corrected through-the-net time. IDEA-034's headline 0.84 was
measured anchoring the window on the *manual* mark (the actual swish, ~0.8–1.7 s after the
spike); the live candidate does not carry that correction. Re-measured on the
deployment-faithful **rim-spike** time base (what this pass actually receives), the same
features score **ROC-AUC ~0.67, P/R/F1 ~0.64** in 5-fold CV (held-out 35% split: AUC ~0.80,
F1 ~0.67) on the 31 game_long events — comparable to the local-VLM verify (4/6 ≈ 0.67),
NOT 0.84. The dominant stable cue at the spike base is ``rim_max``: a make has less orange
clutter left in the rim band (train means non_make→make: rim_max 261→152) because the ball
is cleanly on its way through, while a clank keeps rattling at the rim. Train-set class
means (non_make → make) over the shipped window: below_max 273→515, below_mean 55→82,
lowest-y-frac 0.67→0.81, rim_max 261→152.

So this ships as an HONEST modest re-scorer (ties the local-VLM verify, zero deps), with a
clear path to the POC's 0.84: feed it the corrected make time, not the raw rim spike — e.g.
have the rim detector emit a make-time hint, or grow the corrected-timing corpus and refit.

Deployment form
---------------
A **class-weighted logistic regression** trained in a /tmp venv (sklearn) on the 4 pooled
features, then folded into RAW-feature-space weights so inference is a few multiply-adds in
pure Python — the StandardScaler is baked into the coefficients (verified to reproduce
sklearn's probabilities to 1e-16). No model file, no JSON: the trained weights are the four
constants below. (A RandomForest was tried — on the rim-spike base it overfit worse than
the logistic, AUC 0.41; the logistic is both the deployable AND the better model here.)

Honesty / scope
---------------
Validated on ONLY ~31 game_long events (small, single fixed-camera game). The big DJI drone
game (moving camera) needs per-segment rim re-localisation and is OUT OF SCOPE. This ships a
usable verify detector now; retrain the coefficients (sklearn in a /tmp venv, fold the
scaler in) and replace the constants below as the corrected-timing corpus grows.
"""
from __future__ import annotations

import dataclasses
import math
import subprocess
import tempfile
from pathlib import Path

from hoopclips import ffmpeg
from hoopclips.detectors.rim import _read_ppm_frame, is_ball_pixel
from hoopclips.events import CandidateEvent

# --- Trained logistic regression (IDEA-035, game_long, rim-spike time base) ---------
# Raw-feature-space weights for FEATURE_ORDER below; scaler folded in. logit = w·x + b,
# p(make) = sigmoid(logit). Fitted on the deployment-faithful rim-spike base (5-fold CV
# AUC ~0.67, F1 ~0.64; held-out AUC ~0.80). Retrain (sklearn in a /tmp venv, fold the
# scaler in) and replace as the corrected-timing corpus grows.
FEATURE_ORDER = ("below_max", "below_mean", "low_max", "rim_max")
_W = (0.0030762716380306563, -0.002831228558881244,
      -0.38242342547226593, -0.00424481964154841)
_B = 0.10458512863217165
# 5-fold CV best-F1 operating point == the natural 0.50 threshold (P=0.58 R=0.70 F1=0.64).
MAKE_THRESHOLD = 0.50

# --- Window + ROI geometry --------------------------------------------------------
# Sample AFTER the rim-spike event over a wide window: the make lands ~0.9 s after the
# spike but with shot-to-shot spread, so 0.5–3.0 s nets the through-the-net moment for
# the bulk of shots. (A tighter +0.9 s window scored lower — the swish time spreads.)
WINDOW_OFFSETS = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0)
RIM_LINE_FRAC = 0.45   # within the ROI, the rim line sits ~45% down; below it is the net
SCAN_FPS = 10.0        # only used if a contiguous stream is ever needed; per-offset here

# Same confidence scale as the other verify passes (local_vlm / gemini_verify).
VERIFIED_CONFIDENCE = 0.85
REJECTED_CONFIDENCE = 0.2


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def make_probability(features: dict[str, float]) -> float:
    """p(make) from the 4 pooled features via the hardcoded logistic. Pure — no ffmpeg."""
    z = _B + sum(_W[i] * float(features[name]) for i, name in enumerate(FEATURE_ORDER))
    return _sigmoid(z)


def frame_signal(width: int, height: int, raw: bytes) -> tuple[int, int, float]:
    """Per-frame orange counts in one ROI PPM frame's RGB bytes:
      (rim-band ball px, below-rim-band ball px, lowest-ball-y as a 0..1 frac of height).
    Pure byte math with the IDEA-001 ball predicate (rim.is_ball_pixel). lowest-y is 0.0
    when no ball pixel is present."""
    rim_line = int(height * RIM_LINE_FRAC)
    rim_count = 0
    below_count = 0
    lowest_y = -1
    for yy in range(height):
        row = yy * width * 3
        for xx in range(width):
            off = row + xx * 3
            if is_ball_pixel(raw[off], raw[off + 1], raw[off + 2]):
                if yy < rim_line:
                    rim_count += 1
                else:
                    below_count += 1
                if yy > lowest_y:
                    lowest_y = yy
    low_frac = (lowest_y / (height - 1)) if (lowest_y >= 0 and height > 1) else 0.0
    return rim_count, below_count, low_frac


def pool_features(per_frame: list[tuple[int, int, float]]) -> dict[str, float]:
    """Pool per-frame (rim, below, low_frac) signals over the window into the 4 features.
      below_max  = max below-rim ball px      below_mean = mean below-rim ball px
      low_max    = max lowest-ball-y frac      rim_max    = max rim-band ball px
    An empty window pools to all-zeros (a no-evidence event scores near the bias)."""
    if not per_frame:
        return {"below_max": 0.0, "below_mean": 0.0, "low_max": 0.0, "rim_max": 0.0}
    rims = [f[0] for f in per_frame]
    belows = [f[1] for f in per_frame]
    lows = [f[2] for f in per_frame]
    return {
        "below_max": float(max(belows)),
        "below_mean": sum(belows) / len(belows),
        "low_max": float(max(lows)),
        "rim_max": float(max(rims)),
    }


def _extract_roi_frame(binary: str, video: Path, t: float,
                       rim_box: tuple[int, int, int, int]) -> tuple[int, int, bytes] | None:
    """Crop the rim ROI at time `t` and return (w, h, raw RGB) as one 8-bit PPM frame,
    or None on extraction failure / clean EOF. Mirrors rim._scan_segment's ffmpeg shape
    (format=rgb24 forces 8-bit PPM even from 10-bit sources)."""
    x, y, w, h = rim_box
    stderr_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [
            binary,
            "-ss", f"{t:.3f}", "-i", str(video),
            "-frames:v", "1",
            "-vf", f"crop={w}:{h}:{x}:{y},format=rgb24",
            "-f", "image2pipe", "-c:v", "ppm",
            "-loglevel", "error", "-",
        ],
        stdout=subprocess.PIPE, stderr=stderr_file,
    )
    try:
        frame = _read_ppm_frame(proc.stdout)
    except Exception:  # noqa: BLE001 — a decode hiccup must not crash a long run
        frame = None
    finally:
        proc.stdout.close()
        proc.wait()
        stderr_file.close()
    if proc.returncode != 0 or frame is None:
        return None
    return frame


def event_features(video: Path, event_t: float, rim_box: tuple[int, int, int, int],
                   duration: float, binary: str | None = None) -> dict[str, float]:
    """Extract the 4 pooled features for one event from `video` over the make window.
    Returns all-zeros if no frame could be read (caller decides the keep/reject policy)."""
    binary = binary or ffmpeg.ffmpeg_path()
    per_frame: list[tuple[int, int, float]] = []
    for off in WINDOW_OFFSETS:
        t = event_t + off
        if duration and t >= duration:
            continue
        fr = _extract_roi_frame(binary, Path(video), t, rim_box)
        if fr is None:
            continue
        per_frame.append(frame_signal(*fr))
    return pool_features(per_frame)


def verify_events(video: Path, events: list[CandidateEvent],
                  rim_box: tuple[int, int, int, int], duration: float,
                  dims: tuple[int, int]) -> list[CandidateEvent]:
    """Re-score each candidate make/non_make with the classical logistic.

    For each event the rim ROI is ffmpeg-cropped over the make window, the 4 features are
    pooled, and p(make) is computed. p >= MAKE_THRESHOLD ⇒ confirmed (confidence raised to
    at least VERIFIED_CONFIDENCE, a ``[classical p=…]`` note). Below ⇒ kept at a low
    confidence with a note, NOT dropped — this is a re-score/flag pass, recall-safe like
    local_vlm: a flaky extraction yields all-zero features (scores near the bias) but
    never crashes the run. `dims` is accepted for signature parity with the other verify
    passes (the ROI is the given rim_box; no clamping needed here)."""
    video = Path(video)
    try:
        binary = ffmpeg.ffmpeg_path()
    except ffmpeg.FFmpegError:
        return list(events)  # cannot run → leave candidates untouched (recall-safe)

    out: list[CandidateEvent] = []
    for event in events:
        feats = event_features(video, event.t, rim_box, duration, binary=binary)
        prob = make_probability(feats)
        prefix = f"{event.note} " if event.note else ""
        if prob >= MAKE_THRESHOLD:
            out.append(dataclasses.replace(
                event,
                confidence=max(event.confidence, VERIFIED_CONFIDENCE),
                note=f"{prefix}[classical make p={prob:.2f}]",
            ))
        else:
            out.append(dataclasses.replace(
                event,
                confidence=min(event.confidence, REJECTED_CONFIDENCE),
                note=f"{prefix}[classical non_make p={prob:.2f} — kept for review]",
            ))
    return out
