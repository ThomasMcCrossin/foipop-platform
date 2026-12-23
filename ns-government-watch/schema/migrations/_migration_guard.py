#!/usr/bin/env python3
"""Shared target guards for the local migration drivers (issue #13 review R2).

The July/August migration and revert drivers previously kept their canonical/
remote refusal logic in ``main()`` only, so importing ``migrate()`` /
``revert()`` and calling them directly (as tests do, and as the canonical apply
plan does) bypassed every guard. This module is imported by all three drivers
and their library entry points call it directly, so the guard is not
bypassable by construction.

Guards, in order:
1. Refuse anything that looks like a remote target (``d1://``, ``https://`, ...).
2. Refuse the canonical basename, in any directory, and the canonical checkout
   data directory regardless of file basename.
3. Refuse any target whose inode is the canonical database's inode: this
   catches hardlinks (``ln canonical.sqlite copy.sqlite`` passes the basename
   and directory checks while writing the canonical file) and other aliasing
   that ``Path.resolve()`` cannot see.

``canonical_candidate_paths()`` is a function so tests can point it at a
scratch file without touching the real canonical database.
"""

from __future__ import annotations

import os
from pathlib import Path

CANONICAL_BASENAME = "ns-government-watch-v1.sqlite"
CANONICAL_DIR_MARKERS = ("NS-FOI/ns-government-watch/data",)
REMOTE_SCHEMES = ("http://", "https://", "d1://", "wrangler://")


def canonical_candidate_paths() -> list[Path]:
    """Absolute paths the canonical database may live at on this host.

    Override with the ``NS_FOI_CANONICAL_DB`` environment variable for hosts
    whose layout differs; tests patch this function to a scratch file.
    """
    candidates: list[Path] = []
    env = os.environ.get("NS_FOI_CANONICAL_DB")
    if env:
        path = Path(env).expanduser()
        if not path.is_absolute():
            raise ValueError(f"NS_FOI_CANONICAL_DB must be an absolute path, got {env!r}")
        candidates.append(path)
    candidates.append(Path(__file__).resolve().parents[2] / "data" / CANONICAL_BASENAME)
    candidates.append(
        Path.home().resolve()
        / "NS-FOI" / "ns-government-watch" / "data" / CANONICAL_BASENAME
    )
    return candidates


def assert_safe_target(database: str | Path) -> None:
    """Raise ValueError when the target looks canonical, remote or aliased."""
    text = str(database)
    lowered = text.lower()
    for scheme in REMOTE_SCHEMES:
        if lowered.startswith(scheme):
            raise ValueError(
                f"refusing remote target: {scheme}... is not allowed for this driver"
            )
    try:
        path = Path(database)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        raise ValueError(f"refusing unusable target: {database!r}") from exc
    resolved = path.resolve()
    if resolved.name == CANONICAL_BASENAME:
        raise ValueError(
            "refusing canonical database: "
            f"{CANONICAL_BASENAME} may only be backed up read-only, never "
            "migrated in place"
        )
    for marker in CANONICAL_DIR_MARKERS:
        if marker.lower() in str(resolved).lower():
            raise ValueError(
                "refusing canonical checkout data directory: rehearsal targets "
                "must be copies in an adjacent artifact store"
            )
    _refuse_hardlinked_canonical(resolved)


def _refuse_hardlinked_canonical(resolved: Path) -> None:
    target_stat = _safe_stat(resolved)
    if target_stat is None:
        return  # target does not exist yet; the name/marker checks above apply
    target_identity = (target_stat.st_dev, target_stat.st_ino)
    for candidate in canonical_candidate_paths():
        candidate_stat = _safe_stat(candidate)
        if candidate_stat is None:
            continue
        if (candidate_stat.st_dev, candidate_stat.st_ino) == target_identity:
            raise ValueError(
                f"refusing target {resolved}: it is the same file (same device"
                f"/inode) as canonical {candidate}; hardlinks and aliases to "
                "the canonical database are never valid migration targets"
            )


def _safe_stat(path: Path):
    try:
        return path.stat()
    except OSError:
        return None