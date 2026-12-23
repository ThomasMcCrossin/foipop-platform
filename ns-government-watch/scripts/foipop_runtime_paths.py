#!/usr/bin/env python3
"""Shared runtime paths for FOIPOP corpus and experiment artifacts.

Data defaults live inside the checkout; the compact publish journal is per user.
Environment variables (absolute paths) override them. Data left in an old location is
never silently replaced by an empty root: resolving a default then stops and names the
variable to set. Resolve at use time, never at import.
"""

from __future__ import annotations

import os
from pathlib import Path


def shared_checkout_root(root: Path) -> Path:
    """The main checkout for a linked git worktree (so worktrees share state), else ``root``."""
    try:
        admin = Path((root / ".git").read_text(encoding="utf-8").removeprefix("gitdir:").strip())
        admin = admin if admin.is_absolute() else root / admin
        common = (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except OSError:  # a normal checkout (.git is a directory) or not a checkout
        return root
    return common.parent if common.name == ".git" else root


REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED_ROOT = shared_checkout_root(REPO_ROOT)
LEGACY_HOME = Path.home()
CANONICAL_DATABASE_PARTS = ("ns-government-watch", "data", "ns-government-watch-v1.sqlite")


class PathConfigError(SystemExit):
    """A required location is unset or ambiguous; exits with the message."""


def _override(env: str) -> Path | None:
    value = os.environ.get(env)
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise PathConfigError(f"{env} must be an absolute path, got {value!r}")
    return path.resolve()


def _resolve(env: str, default: Path, legacy: Path) -> Path:
    override = _override(env)
    if override:
        return override
    if os.path.lexists(legacy) and not default.exists():
        raise PathConfigError(
            f"existing data found at {legacy} but {env} is unset and {default} does not exist; "
            f"set {env}={legacy} to keep using it, or create {default} to start fresh")
    return default


def artifacts_root() -> Path:
    return _resolve("FOIPOP_ARTIFACTS_ROOT", SHARED_ROOT / ".artifacts", LEGACY_HOME / "ns-government-watch-artifacts")


def corpus_root() -> Path:
    return artifacts_root() / "foipop-corpus"


def processing_tools_experiment_database() -> Path:
    return corpus_root() / "experiments" / "foipop-processing-tools" / "cobequid-three-doc-starter.sqlite"


def compact_publish_journal_root() -> Path:
    """Holds the per-D1-target lock and cost journal: one per user, so all clones agree on it."""
    name = "ns-foi-compact-publish"
    override = _override("FOIPOP_STATE_ROOT")
    if override:
        return override / name
    # Not XDG_STATE_HOME: a shell that sets it and a timer that does not would take different locks.
    return LEGACY_HOME / ".local" / "state" / name


def canonical_database() -> Path:
    return _resolve("NS_FOI_CANONICAL_DB", REPO_ROOT.joinpath(*CANONICAL_DATABASE_PARTS),
                    LEGACY_HOME.joinpath("NS-FOI", *CANONICAL_DATABASE_PARTS))


def is_canonical_database(database: Path) -> bool:
    """Whether ``database`` is, or aliases, any location the canonical database lives at."""
    roots = (REPO_ROOT, SHARED_ROOT, LEGACY_HOME / "NS-FOI")
    candidates = [root.joinpath(*CANONICAL_DATABASE_PARTS) for root in roots]
    candidates.append(_override("NS_FOI_CANONICAL_DB"))
    return any(database.resolve() == c.resolve()
               or (database.exists() and c.exists() and os.path.samefile(database, c))
               for c in candidates if c)


def protected_checkouts() -> tuple[Path, ...]:
    """Checkouts that private release output must never be written into."""
    return (REPO_ROOT, SHARED_ROOT, LEGACY_HOME / "NS-FOI")


def archive_remote(value: str | None = None) -> str:
    """rclone remote of the PDF archive (``<remote>:<path>``); there is no default."""
    value = value or os.environ.get("FOIPOP_ARCHIVE_REMOTE")
    if not value:
        raise PathConfigError("no PDF archive remote: set FOIPOP_ARCHIVE_REMOTE or pass the remote flag")
    return value.rstrip("/")
