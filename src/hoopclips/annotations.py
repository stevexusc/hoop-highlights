"""Project player aliases and independent per-clip annotation state.

The three player-related concepts deliberately have separate persisted namespaces:

``scorer_overrides``
    Deliberate human corrections to scorer attribution. Missing clips resolve from a
    trusted imported event first, then the project-level Primary player default.
``target_highlights``
    Explicitly reviewed Player 1 highlight roles: made shot, assist, or not a
    highlight. Merely being visible never implies any of these actions.
``target_presence``
    Legacy visibility reviews retained for backward compatibility only.
``spotlights``
    Reviewed spotlight-track references. Tracking manifests remain separate artifacts.

The old moving-color roster is not consulted here. Its ``cXX`` identifiers are visual
presence hints, never player identities.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 2
STATE_FILENAME = "player_annotations.json"
LEGACY_FILENAME = "clip_shooters.json"
PRIMARY_PLAYER_ID = "p00"
DEFAULT_PRIMARY_NAME = "Primary player"
PLAYER_IDS = {f"p{i:02d}" for i in range(1, 6)}
SCORER_IDS = {PRIMARY_PLAYER_ID, *PLAYER_IDS}
SCORER_SOURCES = {"default", "human", "imported"}
PRESENCE_SOURCES = {"human", "assisted"}
HIGHLIGHT_SOURCES = {"human", "imported"}
HIGHLIGHT_ROLES = {"shot", "assist", "none"}


class AnnotationError(ValueError):
    """Invalid player annotation state or input."""


def state_path(workdir: Path) -> Path:
    return Path(workdir) / STATE_FILENAME


def default_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "primary_player": {
            "id": PRIMARY_PLAYER_ID,
            "name": DEFAULT_PRIMARY_NAME,
        },
        "scorer_overrides": {},
        "target_highlights": {},
        "target_presence": {},
        "spotlights": {},
        "shot_reviews": {},  # explicit human denials; unreviewed is never a negative
    }


def player_label(player_id: str, primary_name: str = DEFAULT_PRIMARY_NAME) -> str:
    if player_id == PRIMARY_PLAYER_ID:
        return primary_name
    if player_id in PLAYER_IDS:
        return f"Player {int(player_id[1:])}"
    return player_id


def _clean_name(value: object) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        return DEFAULT_PRIMARY_NAME
    if len(name) > 80:
        raise AnnotationError("primary player name must be 80 characters or fewer")
    return name


def validate_primary_name(value: object) -> str:
    """Return the normalized project display name or raise before any clip mutation."""
    return _clean_name(value)


def _normalize_override(value: object, primary_name: str) -> dict[str, str] | None:
    # Version-0/legacy values were bare p01..p05 strings.
    player = (
        value
        if isinstance(value, str)
        else value.get("player") if isinstance(value, dict) else None
    )
    if player not in SCORER_IDS:
        return None
    return {
        "player": str(player),
        "label": player_label(str(player), primary_name),
        "source": "human",
    }


def _normalize_presence(value: object, primary_name: str) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    player = value.get("player")
    present = value.get("present")
    source = value.get("source")
    if player not in SCORER_IDS or not isinstance(present, bool):
        return None
    if source not in PRESENCE_SOURCES:
        return None
    return {
        "player": str(player),
        "label": player_label(str(player), primary_name),
        "present": present,
        "source": str(source),
    }


def _normalize_highlight(value: object, primary_name: str) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    player = value.get("player")
    role = value.get("role")
    source = value.get("source")
    if player not in SCORER_IDS or role not in HIGHLIGHT_ROLES:
        return None
    if source not in HIGHLIGHT_SOURCES:
        return None
    return {
        "player": str(player),
        "label": player_label(str(player), primary_name),
        "role": str(role),
        "source": str(source),
    }


def _normalize_state(payload: object) -> dict[str, Any]:
    state = default_state()
    if not isinstance(payload, dict):
        return state
    primary = payload.get("primary_player")
    if isinstance(primary, dict):
        state["primary_player"]["name"] = _clean_name(primary.get("name"))
    primary_name = state["primary_player"]["name"]
    raw_overrides = payload.get("scorer_overrides")
    if isinstance(raw_overrides, dict):
        for raw_index, value in raw_overrides.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 1:
                continue
            override = _normalize_override(value, primary_name)
            if override:
                state["scorer_overrides"][str(index)] = override
    raw_presence = payload.get("target_presence")
    if isinstance(raw_presence, dict):
        for raw_index, value in raw_presence.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 1:
                continue
            presence = _normalize_presence(value, primary_name)
            if presence:
                state["target_presence"][str(index)] = presence
    raw_highlights = payload.get("target_highlights")
    if isinstance(raw_highlights, dict):
        for raw_index, value in raw_highlights.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 1:
                continue
            highlight = _normalize_highlight(value, primary_name)
            if highlight:
                state["target_highlights"][str(index)] = highlight
    spotlights = payload.get("spotlights")
    if isinstance(spotlights, dict):
        state["spotlights"] = spotlights
    reviews = payload.get("shot_reviews")
    if isinstance(reviews, dict):
        for raw_index, value in reviews.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index > 0 and value == {"decision": "deny", "source": "human"}:
                state["shot_reviews"][str(index)] = dict(value)
    return state


def _load_legacy(workdir: Path) -> dict[str, Any] | None:
    """Read the short-lived v1 ``clip_shooters.json`` format without rewriting it.

    Every stored row remains a human override. Missing rows now resolve to p00 rather
    than inheriting the old implicit p01 default.
    """
    path = Path(workdir) / LEGACY_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return None
    clips = payload.get("clips") if isinstance(payload, dict) else None
    if not isinstance(clips, dict):
        return None
    state = default_state()
    for raw_index, player in clips.items():
        override = _normalize_override(player, DEFAULT_PRIMARY_NAME)
        if override:
            state["scorer_overrides"][str(raw_index)] = override
    return state


def load_state(workdir: Path) -> dict[str, Any]:
    path = state_path(workdir)
    try:
        return _normalize_state(json.loads(path.read_text()))
    except (OSError, ValueError, TypeError, AnnotationError):
        return _load_legacy(Path(workdir)) or default_state()


def save_state(workdir: Path, state: dict[str, Any]) -> None:
    clean = _normalize_state(state)
    path = state_path(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(json.dumps(clean, indent=2) + "\n")
    temp.replace(path)


def configure_primary_player(workdir: Path, name: str) -> dict[str, Any]:
    state = load_state(workdir)
    clean_name = validate_primary_name(name)
    state["primary_player"] = {"id": PRIMARY_PLAYER_ID, "name": clean_name}
    # Refresh labels for a deliberate p00 correction while keeping all semantics intact.
    for override in state["scorer_overrides"].values():
        if override["player"] == PRIMARY_PLAYER_ID:
            override["label"] = clean_name
    save_state(workdir, state)
    return state


def update_scorer_overrides(
    workdir: Path,
    overrides: dict[int, str],
    *,
    clear_indices: set[int] | None = None,
) -> dict[str, Any]:
    state = load_state(workdir)
    primary_name = state["primary_player"]["name"]
    for index in clear_indices or set():
        state["scorer_overrides"].pop(str(index), None)
    for index, player in overrides.items():
        if index < 1:
            raise AnnotationError(f"bad clip index {index!r}")
        if player not in SCORER_IDS:
            raise AnnotationError(
                f"bad player {player!r} for clip {index} — use p00..p05"
            )
        state["scorer_overrides"][str(index)] = {
            "player": player,
            "label": player_label(player, primary_name),
            "source": "human",
        }
    save_state(workdir, state)
    return state


def scorer_overrides(state: dict[str, Any]) -> dict[int, str]:
    return {
        int(index): value["player"]
        for index, value in state.get("scorer_overrides", {}).items()
        if isinstance(value, dict) and value.get("player") in SCORER_IDS
    }


def update_target_presence(
    workdir: Path,
    player: str,
    *,
    present_indices: set[int],
    absent_indices: set[int] | None = None,
    source: str = "assisted",
) -> dict[str, Any]:
    """Record a reviewed target-presence pass without changing scorer attribution."""
    if player not in SCORER_IDS:
        raise AnnotationError(f"bad player {player!r} — use p00..p05")
    if source not in PRESENCE_SOURCES:
        raise AnnotationError(f"bad presence source {source!r}")
    absent = absent_indices or set()
    overlap = present_indices & absent
    if overlap:
        raise AnnotationError(
            f"clip {min(overlap)} cannot be both present and absent"
        )
    reviewed = present_indices | absent
    if any(index < 1 for index in reviewed):
        raise AnnotationError("clip indices must be positive")

    state = load_state(workdir)
    label = player_label(player, state["primary_player"]["name"])
    for index in sorted(reviewed):
        state["target_presence"][str(index)] = {
            "player": player,
            "label": label,
            "present": index in present_indices,
            "source": source,
        }
    save_state(workdir, state)
    return state


def update_target_highlights(
    workdir: Path,
    player: str,
    *,
    shot_indices: set[int] | None = None,
    assist_indices: set[int] | None = None,
    none_indices: set[int] | None = None,
    source: str = "human",
) -> dict[str, Any]:
    """Record explicit action roles without inferring them from player visibility."""
    if player not in SCORER_IDS:
        raise AnnotationError(f"bad player {player!r} — use p00..p05")
    if source not in HIGHLIGHT_SOURCES:
        raise AnnotationError(f"bad highlight source {source!r}")
    groups = {
        "shot": set(shot_indices or set()),
        "assist": set(assist_indices or set()),
        "none": set(none_indices or set()),
    }
    seen: dict[int, str] = {}
    for role, indices in groups.items():
        for index in indices:
            if index < 1:
                raise AnnotationError("clip indices must be positive")
            if index in seen:
                raise AnnotationError(
                    f"clip {index} cannot be both {seen[index]} and {role}"
                )
            seen[index] = role
    state = load_state(workdir)
    label = player_label(player, state["primary_player"]["name"])
    for index, role in sorted(seen.items()):
        state["target_highlights"][str(index)] = {
            "player": player,
            "label": label,
            "role": role,
            "source": source,
        }
    save_state(workdir, state)
    return state


def resolve_scorer(
    state: dict[str, Any],
    clip_index: int,
    *,
    imported_player: str = "",
) -> dict[str, str]:
    """Resolve human correction > imported event > project Primary default."""
    override = state.get("scorer_overrides", {}).get(str(clip_index))
    if isinstance(override, dict) and override.get("player") in SCORER_IDS:
        return {
            "player": override["player"],
            "label": str(override.get("label") or override["player"]),
            "source": "human",
        }
    imported = " ".join(str(imported_player or "").split())
    if imported:
        return {"player": imported, "label": imported, "source": "imported"}
    primary = state.get("primary_player", {})
    name = _clean_name(primary.get("name") if isinstance(primary, dict) else "")
    return {"player": PRIMARY_PLAYER_ID, "label": name, "source": "default"}


def scorer_matches(resolved: dict[str, str], key: str) -> bool:
    wanted = str(key).strip().casefold()
    return wanted in {
        str(resolved.get("player", "")).casefold(),
        str(resolved.get("label", "")).casefold(),
    }
