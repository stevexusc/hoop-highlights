"""Versioned local evidence ledger for Primary-player spotlight learning.

The ledger is append-only JSONL. It records proposals *before* the human answer and keeps
corrections, rejections, skips, and failures—not only successful clicks. Large private
assets (crops, embeddings, trajectories) are referenced by local relative paths.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


SCHEMA_VERSION = 1
LEDGER_FILENAME = "selection_evidence.jsonl"
ACTIONS = {"seed", "proposal", "accept", "correction", "rejection", "skip", "failure"}
OUTCOMES = {"pending", "accepted", "corrected", "rejected", "skipped", "failed"}
CONSENT_VALUES = {"no", "local_adaptation", "evaluation", "broader_training"}


class EvidenceError(ValueError):
    """A selection-evidence record is incomplete or invalid."""


def ledger_path(workdir: Path) -> Path:
    return Path(workdir) / LEDGER_FILENAME


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvidenceError(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise EvidenceError(f"{field} must be finite")
    return number


def _normalized(value: object, field: str) -> float:
    number = _finite_number(value, field)
    if not 0.0 <= number <= 1.0:
        raise EvidenceError(f"{field} must be between 0 and 1")
    return number


def _validate_prompt(prompt: object) -> None:
    if prompt is None:
        return
    if not isinstance(prompt, dict):
        raise EvidenceError("prompt must be an object or null")
    kind = prompt.get("kind")
    if kind == "point":
        _normalized(prompt.get("x"), "prompt.x")
        _normalized(prompt.get("y"), "prompt.y")
    elif kind == "box":
        x = _normalized(prompt.get("x"), "prompt.x")
        y = _normalized(prompt.get("y"), "prompt.y")
        w = _normalized(prompt.get("w"), "prompt.w")
        h = _normalized(prompt.get("h"), "prompt.h")
        if w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
            raise EvidenceError("prompt box must have positive size and fit the frame")
    else:
        raise EvidenceError("prompt.kind must be point or box")


def validate_record(record: object) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise EvidenceError("evidence record must be an object")
    if record.get("schema_version") != SCHEMA_VERSION:
        raise EvidenceError(f"schema_version must be {SCHEMA_VERSION}")
    for field in ("record_id", "recorded_at"):
        if not str(record.get(field) or "").strip():
            raise EvidenceError(f"{field} is required")
    game = record.get("game")
    clip = record.get("clip")
    if not isinstance(game, dict) or not str(game.get("fingerprint") or "").strip():
        raise EvidenceError("game.fingerprint is required")
    if not isinstance(clip, dict):
        raise EvidenceError("clip is required")
    if not isinstance(clip.get("index"), int) or clip["index"] < 1:
        raise EvidenceError("clip.index must be a positive integer")
    if not str(clip.get("fingerprint") or "").strip():
        raise EvidenceError("clip.fingerprint is required")
    if record.get("action") not in ACTIONS:
        raise EvidenceError(f"action must be one of {sorted(ACTIONS)}")
    if record.get("outcome") not in OUTCOMES:
        raise EvidenceError(f"outcome must be one of {sorted(OUTCOMES)}")
    _finite_number(record.get("frame_time_s"), "frame_time_s")
    _validate_prompt(record.get("prompt"))
    proposal = record.get("proposal")
    if proposal is not None:
        if not isinstance(proposal, dict):
            raise EvidenceError("proposal must be an object or null")
        if proposal.get("confidence") is not None:
            _normalized(proposal.get("confidence"), "proposal.confidence")
        if proposal.get("margin") is not None:
            _finite_number(proposal.get("margin"), "proposal.margin")
    for field in ("approved_tracklet", "positive_samples", "hard_negatives", "versions"):
        value = record.get(field)
        expected = dict if field in {"approved_tracklet", "versions"} else list
        if value is not None and not isinstance(value, expected):
            raise EvidenceError(f"{field} must be {expected.__name__} or null")
    consent = record.get("consent")
    if not isinstance(consent, list) or not consent:
        raise EvidenceError("consent must be a non-empty list")
    unknown = set(consent) - CONSENT_VALUES
    if unknown or ("no" in consent and len(consent) > 1):
        raise EvidenceError(f"invalid consent values: {sorted(unknown or set(consent))}")
    return record


def new_record(
    *,
    game_fingerprint: str,
    video_name: str,
    clip_index: int,
    clip_fingerprint: str,
    clip_name: str,
    frame_time_s: float,
    action: str,
    outcome: str,
    prompt: dict[str, Any] | None = None,
    proposal: dict[str, Any] | None = None,
    approved_tracklet: dict[str, Any] | None = None,
    positive_samples: list[dict[str, Any]] | None = None,
    hard_negatives: list[dict[str, Any]] | None = None,
    versions: dict[str, Any] | None = None,
    consent: list[str] | None = None,
) -> dict[str, Any]:
    record = {
        "schema_version": SCHEMA_VERSION,
        "record_id": str(uuid4()),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "game": {"fingerprint": game_fingerprint, "video_name": video_name},
        "clip": {
            "index": clip_index,
            "fingerprint": clip_fingerprint,
            "name": clip_name,
        },
        "frame_time_s": frame_time_s,
        "action": action,
        "outcome": outcome,
        "prompt": prompt,
        # This must be the pre-label proposal. It is never rewritten after the answer.
        "proposal": proposal,
        "approved_tracklet": approved_tracklet,
        "positive_samples": positive_samples or [],
        "hard_negatives": hard_negatives or [],
        "versions": versions or {},
        "consent": consent or ["no"],
    }
    return validate_record(record)


def append_record(workdir: Path, record: dict[str, Any]) -> Path:
    clean = validate_record(record)
    path = ledger_path(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(clean, separators=(",", ":"), sort_keys=True) + "\n"
    # One os.write call with O_APPEND keeps each small record intact for the local,
    # single-process workflow and avoids rewriting previously reviewed evidence.
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    return path
