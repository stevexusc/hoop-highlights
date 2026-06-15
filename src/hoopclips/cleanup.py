"""Disk cleanup for hoopclips workdirs — free space without losing the training data.

A finished run leaves a workdir (default ``out/``) holding gigabytes of regenerable
media: the cut clips (``review/``, ``confirmed/``), the assembled ``reel.mp4``, the
merged phone-split ``merged.mp4``, roster thumbnails, the scan ``cache/`` and any
``proxy.mp4`` / ``*.part`` temp files. All of those rebuild from the source video plus
the recorded timestamps, so they are safe to delete.

What must NEVER be deleted is the small-but-precious corpus that improves future runs:
the central ``dataset/`` (``manifest.jsonl`` + labeled crop frames that train the local
make/non-make detector), any ``labels.csv`` ground truth, and ``benchmarks/results/``
accuracy history. This module hard-refuses to remove a directory named ``dataset`` no
matter what, and never lists ``labels.csv`` for deletion.

Two tiers:

* default (always safe) — derived media only: ``review/`` ``confirmed/`` ``players/``
  ``cache/`` ``reel.mp4`` ``reel.concat.txt`` ``merged.mp4`` ``proxy.mp4`` ``*.part``.
* ``--videos`` (opt-in, IRREVERSIBLE) — also the uploaded source videos: any ``*.mp4`` /
  ``*.MP4`` at the workdir root that is not one of the derived files above. The user may
  have no other copy, so this is gated behind an explicit flag.

The CLI defaults to ``--dry-run`` (report only): deletion needs ``--delete``. This is the
disk-level, cross-workdir counterpart to the web app's ``_reset_workdir`` (which clears a
single workdir's derived artifacts and likewise never touches ``dataset/``).
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

# --- the keep/delete vocabulary (shared shape with webapp._reset_workdir) -------------

# Directories of derived media removed wholesale (always-safe tier).
DERIVED_DIRS: tuple[str, ...] = ("review", "confirmed", "players", "cache")

# Single derived files removed by name (always-safe tier). reel.concat.txt is the
# transient ffmpeg concat list written next to reel.mp4.
DERIVED_FILES: tuple[str, ...] = (
    "reel.mp4",
    "reel.concat.txt",
    "merged.mp4",
    "proxy.mp4",
)

# Glob patterns for derived temp files (always-safe tier): aborted streamed uploads.
DERIVED_GLOBS: tuple[str, ...] = ("*.part",)

# Source-video extensions considered for the --videos tier (root-level only).
VIDEO_SUFFIXES: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".avi", ".m4v"})

# Names we refuse to delete under any tier. ``dataset`` is the training corpus; a
# directory by that name is sacrosanct anywhere we walk. ``labels.csv`` is per-workdir
# ground truth. ``benchmarks`` holds the accuracy history (it normally lives outside a
# workdir, but guard it regardless).
PROTECTED_NAMES: frozenset[str] = frozenset({"dataset", "labels.csv", "benchmarks"})


class CleanupError(ValueError):
    """A refused/unsafe cleanup request (expected error → CLI exit 2)."""


@dataclass
class CleanupItem:
    """One thing that would be (or was) removed, with its on-disk size in bytes."""

    path: Path
    category: str  # one of: clips, reel, merged, proxy, cache, players, temp, source-video
    bytes: int


@dataclass
class CleanupPlan:
    """What a clean would touch in one workdir: the removable items + skip notes."""

    workdir: Path
    items: list[CleanupItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(item.bytes for item in self.items)

    def by_category(self) -> dict[str, int]:
        """Bytes grouped by category, for the per-category report."""
        out: dict[str, int] = {}
        for item in self.items:
            out[item.category] = out.get(item.category, 0) + item.bytes
        return out


def _is_protected(path: Path) -> bool:
    """A path is protected if it *is* or lives *under* any PROTECTED_NAMES entry."""
    if path.name in PROTECTED_NAMES:
        return True
    return any(part in PROTECTED_NAMES for part in path.parts)


def _path_size(path: Path) -> int:
    """Total bytes for a file or (recursively) a directory; 0 if missing."""
    try:
        if path.is_dir() and not path.is_symlink():
            total = 0
            for child in path.rglob("*"):
                if child.is_file() and not child.is_symlink():
                    total += child.stat().st_size
            return total
        if path.is_file() or path.is_symlink():
            return path.stat().st_size
    except OSError:
        return 0
    return 0


def _human(n: int) -> str:
    """Human-readable byte size (matches doctor.py's GB style at the top end)."""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # pragma: no cover - unreachable, loop returns first


def build_plan(workdir: Path, *, include_videos: bool = False) -> CleanupPlan:
    """Enumerate the removable artifacts in *workdir* without deleting anything.

    Always-safe derived media is included unconditionally. Root-level source videos are
    included only when *include_videos* is true. ``dataset/`` / ``labels.csv`` /
    ``benchmarks/`` are never included (and a hard guard in :func:`apply` backstops this).
    """
    workdir = Path(workdir)
    plan = CleanupPlan(workdir=workdir)
    if not workdir.exists():
        plan.notes.append(f"workdir does not exist: {workdir}")
        return plan
    if not workdir.is_dir():
        raise CleanupError(f"not a directory: {workdir}")

    # Derived media directories.
    for name in DERIVED_DIRS:
        target = workdir / name
        if target.is_dir() and not target.is_symlink():
            category = "clips" if name in ("review", "confirmed") else name
            plan.items.append(CleanupItem(target, category, _path_size(target)))

    # Derived files by exact name.
    for name in DERIVED_FILES:
        target = workdir / name
        if target.is_file():
            category = {
                "reel.mp4": "reel",
                "reel.concat.txt": "reel",
                "merged.mp4": "merged",
                "proxy.mp4": "proxy",
            }[name]
            plan.items.append(CleanupItem(target, category, _path_size(target)))

    # Derived temp files (aborted uploads).
    for pattern in DERIVED_GLOBS:
        for target in sorted(workdir.glob(pattern)):
            if target.is_file():
                plan.items.append(CleanupItem(target, "temp", _path_size(target)))

    # Source videos — opt-in, irreversible. Only root-level video files that are NOT one
    # of the derived video names we already handled above.
    derived_video_names = {n for n in DERIVED_FILES if Path(n).suffix.lower() in VIDEO_SUFFIXES}
    source_videos = [
        child
        for child in sorted(workdir.iterdir())
        if child.is_file()
        and child.suffix.lower() in VIDEO_SUFFIXES
        and child.name not in derived_video_names
    ]
    if include_videos:
        for video in source_videos:
            plan.items.append(CleanupItem(video, "source-video", _path_size(video)))
    elif source_videos:
        kept = ", ".join(v.name for v in source_videos)
        plan.notes.append(
            f"kept {len(source_videos)} source video(s) ({kept}) — pass --videos to remove"
        )

    # Reassuring note: confirm the corpus is being preserved if it lives here.
    if (workdir / "dataset").exists() or (workdir / "labels.csv").exists():
        plan.notes.append("preserved dataset/ and/or labels.csv (training corpus — never deleted)")

    return plan


def apply(plan: CleanupPlan) -> int:
    """Delete every item in *plan*; return total bytes actually freed.

    Hard backstop: refuses (raises :class:`CleanupError`) if any item is protected — a
    bug upstream must never get this far. Idempotent: silently skips already-gone paths.
    """
    freed = 0
    for item in plan.items:
        if _is_protected(item.path):
            raise CleanupError(f"refusing to delete protected path: {item.path}")
        path = item.path
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            # Best-effort: a vanished/locked path should not abort the whole sweep.
            continue
        freed += item.bytes
    return freed


def find_workdirs(root: Path) -> list[Path]:
    """Find candidate workdirs under *root* for --all-workdirs.

    A workdir is any immediate subdirectory that looks like a pipeline output dir — it
    contains at least one derived artifact (a DERIVED_DIR, a DERIVED_FILE, or a known
    metadata JSON). ``dataset`` and ``benchmarks`` are excluded by name. *root* itself is
    included when it looks like a workdir.
    """
    root = Path(root)
    candidates: list[Path] = []

    def looks_like_workdir(d: Path) -> bool:
        if not d.is_dir():
            return False
        for name in DERIVED_DIRS + DERIVED_FILES:
            if (d / name).exists():
                return True
        for meta in ("candidates.json", "clips.json", "players.json", "ranking.json"):
            if (d / meta).exists():
                return True
        return False

    if looks_like_workdir(root):
        candidates.append(root)
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if child.name in PROTECTED_NAMES or child.name.startswith("."):
                continue
            if child.resolve() == root.resolve():
                continue
            if looks_like_workdir(child):
                candidates.append(child)
    # De-dupe while preserving order.
    seen: set[Path] = set()
    unique: list[Path] = []
    for c in candidates:
        rc = c.resolve()
        if rc not in seen:
            seen.add(rc)
            unique.append(c)
    return unique


def format_report(plan: CleanupPlan, *, dry_run: bool) -> str:
    """Render a per-category byte report for one workdir's plan."""
    verb = "would free" if dry_run else "freed"
    lines = [f"{plan.workdir}:"]
    cats = plan.by_category()
    if not cats:
        lines.append("  (nothing to clean)")
    else:
        for category in sorted(cats, key=lambda c: -cats[c]):
            lines.append(f"  {category:<14} {_human(cats[category]):>10}")
        lines.append(f"  {'TOTAL':<14} {_human(plan.total_bytes):>10}  ({verb})")
    for note in plan.notes:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def clean(
    workdir: Path,
    *,
    delete: bool = False,
    include_videos: bool = False,
    all_workdirs: bool = False,
) -> int:
    """Run a clean over one workdir (or all under it) and print a report.

    Returns the total bytes freed (or that *would* be freed in dry-run). Default is a
    dry run; *delete* must be true to actually remove files.
    """
    workdir = Path(workdir)
    targets = find_workdirs(workdir) if all_workdirs else [workdir]
    if all_workdirs and not targets:
        print(f"no workdirs found under {workdir}")
        return 0

    dry_run = not delete
    grand_total = 0
    reports: list[str] = []
    for target in targets:
        plan = build_plan(target, include_videos=include_videos)
        if delete:
            apply(plan)
        grand_total += plan.total_bytes
        reports.append(format_report(plan, dry_run=dry_run))

    print("\n".join(reports))
    if dry_run:
        print(
            f"\nDRY RUN — nothing deleted. {_human(grand_total)} would be freed. "
            f"Re-run with --delete to remove (add --videos to also remove source videos)."
        )
    else:
        print(f"\nfreed {_human(grand_total)}.")
    return grand_total
