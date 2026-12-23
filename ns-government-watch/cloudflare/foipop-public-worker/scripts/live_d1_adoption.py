#!/usr/bin/env python3
"""Typed, exact-target live D1 adoption adapter (NS-FOI issue #13).

This module is the *authorization* layer between the reviewed copy-only split
runner (`scripts/remote_d1_rehearsal.py`) and the single serving D1 database
named in Tom's issue #13 grant (relay answer `c6037200392`: "just get the
migrations done ASAP", with a fresh verified rollback, sole writer and the
reviewed split runner).

Design boundaries (operator task `task_de4767fd1c8d`, run `8285994942d2`):

* The reviewed rehearsal harness keeps its blanket scratch guard, untouched.
  This adapter does NOT remove `D1_DENYLIST_DB_IDS`, does NOT forge a scratch
  creation receipt, and does NOT monkeypatch the harness. Its runner carries
  its own exact-target allowlist: every `wrangler d1` target token must be the
  one target named in the grant, and any foreign UUID/name is refused.
* The reviewed split *planner* is imported verbatim
  (`remote_d1_rehearsal.build_forward_slices` / `build_reverse_slices`), so
  slice packaging, content addressing and gate ordering are byte-identical to
  the proven 135-slice forward path and the 106-slice reverse path. The
  one-shot batch is refused by construction (the planner is the only path).
* Live WRITES are IMPLEMENTED through the SAME reviewed execution core as
  the rehearsal: the reviewed `build_forward_slices` / `build_reverse_slices`
  planner, the reviewed `forward_copy_gate` / `forward_final_gate` /
  `reverse_backfill_gate` gates, the reviewed content-addressed plan/resume
  helpers and the reviewed versioned phase receipts. The exact-target typed
  runner is the adapter's (`LiveWranglerRunner`); the rehearsal's scratch
  central guards and denylist are untouched and still deny the serving
  database.
* A mutating phase (`apply-forward`, `apply-reverse`) runs only after
  `assert_apply_authorized` proves the typed grant: exact target, approved SQL
  hashes, a fresh hash-verified baseline export with a matching restore hash,
  an OPEN announced maintenance window with a single-writer freeze and no
  competing writer, a Time-Travel bookmark, and a plan content-bound to the
  grant. Anything missing refuses BEFORE any remote IO. Without the captain's
  window/proof the phase is held; with it, it is executable — never
  unconditionally held.
* The grant pins: exact target name/uuid/account, approved migration and revert
  SHA-256, a content-addressed forward plan, a fresh-export rollback snapshot
  (SHA-256 + target binding + schema version + per-table counts), an announced
  maintenance window with a writer-freeze attestation, and a Time-Travel
  bookmark. Any mismatch fails closed.

Everything network-facing is injectable, so the tests stay offline.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import sqlite3
import sys
from functools import lru_cache
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Sequence

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
WORKER_DIR = SCRIPT_DIR.parent
REPO_ROOT = WORKER_DIR.parents[2]

REHEARSAL_PATH = SCRIPT_DIR / "remote_d1_rehearsal.py"
IDENTITY_PATH = SCRIPT_DIR / "check-deployment-identity.py"

MIGRATION_REL = (
    "ns-government-watch/cloudflare/foipop-public-worker/migrations/"
    "0001_remove_obsolete_fields.sql"
)
REVERT_REL = (
    "ns-government-watch/cloudflare/foipop-public-worker/migrations_reverse/"
    "0001_remove_obsolete_fields_revert.sql"
)

# The rollback snapshot is the authoritative safety net. The former flat
# 125 GB floor was only the measured headroom the operator read at preparation
# time, not a real constraint; it would wrongly block a fresh export once the
# canonical SQLite stage occupies disk. The real requirement is a conservative
# working reserve, the actual baseline export bytes, and a bounded local
# restore estimate (the observed restore import is at most ~10 GiB).
EXPORT_RESERVE_BYTES = 32 * (1 << 30)          # 32 GiB working reserve
LOCAL_RESTORE_ESTIMATE_BYTES = 10 * (1 << 30)  # at most ~10 GiB local restore


def required_export_free_bytes(grant: "LiveGrant") -> int:
    """Fresh-export disk floor: reserve + actual export + local restore."""
    return (EXPORT_RESERVE_BYTES + int(grant.baseline.export_bytes)
            + LOCAL_RESTORE_ESTIMATE_BYTES)

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)

# The only account-owned verb set this adapter may invoke. create/delete/drop
# are refused outright; deploy/r2/versions mutations are refused by fragment.
LIVE_ALLOWED_VERBS = frozenset(
    {"execute", "export", "info", "migrations", "time-travel"}
)

# --------------------------------------------------------------------------
# Wrangler's own d1_migrations bookkeeping schema (review B1)
# --------------------------------------------------------------------------

#: The bookkeeping table the committed migration's final slice inserts into.
D1_MIGRATIONS_TABLE = "d1_migrations"

#: The exact statement Wrangler 4.147 emits for its own bookkeeping table
#: (`getCreateMigrationsTableQuery` in
#: node_modules/wrangler/wrangler-dist/cli.js). The adapter never invents a
#: schema: `prepare_migrations_tracking` refuses a present table whose
#: `PRAGMA table_info` (the six-column read) does not match, and creates it
#: from this statement only when absent.
D1_MIGRATIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS d1_migrations ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "name TEXT UNIQUE, "
    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL)"
)

#: `(name, declared type, notnull, pk)` of `PRAGMA table_info(d1_migrations)
#: ` for Wrangler's own DDL above.
D1_MIGRATIONS_COLUMNS = (
    ("id", "INTEGER", 0, 1),
    ("name", "TEXT", 0, 0),
    ("applied_at", "TIMESTAMP", 1, 0),
)

#: Read-only Cloudflare front-door job for every non-mutating phase; the
#: mutating phases use the repository's workers-deploy capability. The
#: `wrangler` shim honours CF_WRANGLER_JOB, so `cf run read -- wrangler …` is
#: reachable without nesting the shim's own job mapping.
LIVE_READ_JOB = "read"
LIVE_WRITE_JOB = "workers-deploy"

ACCOUNT_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.I)


def _load_sibling(module_name: str, path: pathlib.Path):
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - import guard
        raise RuntimeError(f"cannot load {module_name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def rehearsal():
    """The reviewed copy-only harness (loaded by path, never modified)."""
    return _load_sibling("remote_d1_rehearsal", REHEARSAL_PATH)


def identity():
    """The read-only deployment identity audit (loaded by path)."""
    return _load_sibling("foipop_deployment_identity", IDENTITY_PATH)


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> dt.datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def normalize_sql(text: str) -> str:
    """Collapse whitespace so two renderings of the same DDL compare equal."""
    return " ".join(str(text).split()).strip().rstrip(";").strip()


def normalize_ddl(text: str) -> str:
    """Compare DDL ignoring the `IF NOT EXISTS` SQLite strips from storage."""
    stripped = re.sub(r"(?i)create\s+table\s+if\s+not\s+exists", "CREATE TABLE",
                      str(text or ""))
    return normalize_sql(stripped)


def _wrangler_cli_candidates() -> list[pathlib.Path]:
    """Best-effort paths to an installed Wrangler bundle (read-only)."""
    candidates: list[pathlib.Path] = []
    explicit = os.environ.get("WRANGLER_CLI_PATH")
    if explicit:
        candidates.append(pathlib.Path(explicit).expanduser())
    candidates.append(
        WORKER_DIR / "node_modules" / "wrangler" / "wrangler-dist" / "cli.js")
    import glob
    for pattern in (
        str(pathlib.Path.home()
            / ".nvm/versions/node/*/lib/node_modules/wrangler/wrangler-dist/cli.js"),
        str(pathlib.Path.home()
            / ".npm-global/lib/node_modules/wrangler/wrangler-dist/cli.js"),
    ):
        candidates.extend(pathlib.Path(p) for p in glob.glob(pattern))
    which = shutil.which("wrangler")
    if which:
        resolved = pathlib.Path(which).resolve()
        candidates.append(resolved)
        # the cf shim resolves the real binary under NVM_BIN
        nvm_bin = os.environ.get("NVM_BIN")
        if nvm_bin:
            candidates.append(pathlib.Path(nvm_bin) / "wrangler")
    seen: set[str] = set()
    out: list[pathlib.Path] = []
    for c in candidates:
        key = str(c)
        if key not in seen and c.is_file():
            seen.add(key)
            out.append(c)
    return out


@lru_cache(maxsize=8)
def wrangler_own_migrations_ddl(cli_path: pathlib.Path | None = None) -> dict:
    """Read Wrangler's own `d1_migrations` DDL from its installed bundle.

    This is how the adapter avoids an arbitrary schema: the statement it
    applies is the statement Wrangler itself emits (`getCreateMigrationsTableQuery`),
    recovered from the bundle when one is available. Returns
    `{"ddl", "source", "matches_constant"}`; raises when no bundle carries it.
    """
    paths = [cli_path] if cli_path is not None else _wrangler_cli_candidates()
    pattern = re.compile(
        r"CREATE TABLE IF NOT EXISTS \$\{[^}]+\}\(\s*(.*?)\s*\);\s*`",
        re.DOTALL,
    )
    for path in paths:
        if path is None:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in pattern.finditer(text):
            body = match.group(1)
            if "applied_at" not in body or "name" not in body:
                continue
            if "AUTOINCREMENT" not in body.upper():
                continue
            ddl = (f"CREATE TABLE IF NOT EXISTS {D1_MIGRATIONS_TABLE} "
                   f"({normalize_sql(body)})")
            return {
                "ddl": ddl,
                "source": str(path),
                "matches_constant": normalize_sql(ddl)
                == normalize_sql(D1_MIGRATIONS_DDL),
            }
    raise LiveAuthorizationError(
        "could not recover Wrangler's own d1_migrations DDL from any installed "
        "bundle; pass an explicit wrangler cli.js or install Wrangler")


def assert_account_id(account_id: str, *, context: str = "grant target") -> str:
    """A Cloudflare account id is a non-empty 32-hex string, never a placeholder.

    The #13 review flagged that `account_id` was never validated and was empty
    in the prepared grant. Every authorization path checks it, so an unset or
    malformed account refuses before any remote IO.
    """
    value = str(account_id or "").strip()
    if not ACCOUNT_ID_RE.match(value):
        raise LiveAuthorizationError(
            f"{context} account_id must be a non-empty 32-hex Cloudflare account "
            f"id; got {account_id!r}"
        )
    return value


class LiveAdoptionError(RuntimeError):
    """Base class for every refusal in this adapter."""


class LiveAuthorizationError(LiveAdoptionError):
    """The grant does not authorize the requested exact target/artifact."""


class LiveTargetMismatchError(LiveAuthorizationError):
    """A target, snapshot or plan binds a different database than the grant."""


class LivePhaseRefusedError(LiveAdoptionError):
    """The requested phase is not in the live phase allowlist."""


class LiveApplyHeldError(LiveAdoptionError):
    """A mutating live phase was requested while apply is held for review."""


class LivePlanDriftError(LiveAdoptionError):
    """A content-addressed plan no longer matches its recorded SHA-256."""


class LiveGateFailure(LiveAdoptionError):
    """A read-only precondition gate did not pass."""


# --------------------------------------------------------------------------
# Typed grant model
# --------------------------------------------------------------------------


class LivePhase(str, Enum):
    PREFLIGHT = "preflight"
    PREPARE = "prepare"
    BOOKMARK = "bookmark"
    BOUNDS = "bounds"
    EXPORT_BASELINE = "export-baseline"
    LOCAL_VERIFY = "local-verify"
    VERIFY_FORWARD = "verify-forward"
    PLAN = "plan"
    PLAN_REVERSE = "plan-reverse"
    APPLY_FORWARD = "apply-forward"
    APPLY_REVERSE = "apply-reverse"


#: Phases that only read (or write locally, outside the repo).
READ_ONLY_PHASES = frozenset(
    {
        LivePhase.PREFLIGHT,
        LivePhase.BOOKMARK,
        LivePhase.BOUNDS,
        LivePhase.EXPORT_BASELINE,
        LivePhase.LOCAL_VERIFY,
        LivePhase.VERIFY_FORWARD,
        LivePhase.PLAN,
        LivePhase.PLAN_REVERSE,
    }
)

#: The only remote write this adapter owns outside the reviewed apply: creating
#: Wrangler's bookkeeping table when it is absent, before the marker slice.
#: It is idempotent (`IF NOT EXISTS`) and never touches application data.
PREPARE_PHASES = frozenset({LivePhase.PREPARE})

#: The reviewed forward/rollback capabilities. These are executable once the
#: typed grant/window/export/plan proof holds (`assert_apply_authorized`); they
#: are not unconditionally held. No arbitrary manual SQL, deploy, R2, create or
#: delete capability exists here.
APPLY_PHASES = frozenset(
    {
        LivePhase.APPLY_FORWARD,
        LivePhase.APPLY_REVERSE,
    }
)

LIVE_PHASES = READ_ONLY_PHASES | PREPARE_PHASES | APPLY_PHASES


@dataclass(frozen=True)
class LiveTarget:
    """One exact database identity. Attribute names match the harness receipt
    so the reviewed planner (`write_plan`, `load_plan_for_resume`) can bind it
    without any adapter-specific shim."""

    db_name: str
    db_uuid: str
    account_id: str

    def as_target(self) -> dict:
        return {"db_name": self.db_name, "db_uuid": self.db_uuid}


@dataclass(frozen=True)
class ApprovedSql:
    migration_sha256: str
    revert_sha256: str


@dataclass(frozen=True)
class PlanBinding:
    forward_plan_sha256: str
    reverse_plan_sha256: str
    window_rows: int = 250000
    forward_slices_total: int = 0


@dataclass(frozen=True)
class BaselineSnapshot:
    """Fresh, verified rollback export. `target_db_uuid` makes a stale/snapshot
    from a different database impossible to accept."""

    export_path: str
    export_sha256: str
    export_bytes: int
    target_db_uuid: str
    schema_version: str
    total_rows: int
    table_counts: Mapping[str, int] = field(default_factory=dict)
    warning_distributions: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MaintenanceWindow:
    start_utc: str
    end_utc: str
    writer_freeze_attested: bool
    competing_writer: str | None = None

    def is_open(self, at: dt.datetime | None = None) -> bool:
        at = at or dt.datetime.now(dt.timezone.utc)
        return parse_iso(self.start_utc) <= at <= parse_iso(self.end_utc)


@dataclass(frozen=True)
class RollbackPlan:
    bookmark: str
    restore_path: str
    restore_sha256: str
    bulk_restore: bool = False
    public_release_touched: bool = False


@dataclass(frozen=True)
class LiveGrant:
    grant_issue: int
    grant_comment_id: str
    authorized_by: str
    approved_sql: ApprovedSql
    target: LiveTarget
    plan: PlanBinding
    baseline: BaselineSnapshot
    maintenance_window: MaintenanceWindow
    rollback: RollbackPlan
    release_id: str
    access_unchanged: bool = True

    # -- construction -----------------------------------------------------
    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "LiveGrant":
        def need(mapping: Mapping[str, Any], key: str) -> Any:
            if key not in mapping:
                raise LiveAuthorizationError(f"grant missing required key {key!r}")
            return mapping[key]

        sql = need(data, "approved_sql")
        target = need(data, "target")
        plan = need(data, "plan")
        baseline = need(data, "baseline")
        window = need(data, "maintenance_window")
        rollback = need(data, "rollback")
        counts = baseline.get("table_counts") or {}
        if not isinstance(counts, Mapping) or any(
            not isinstance(v, int) for v in counts.values()
        ):
            raise LiveAuthorizationError(
                "grant baseline.table_counts must be a name -> int map"
            )
        warnings = baseline.get("warning_distributions") or {}
        if not isinstance(warnings, Mapping):
            raise LiveAuthorizationError(
                "grant baseline.warning_distributions must be a map"
            )
        return cls(
            grant_issue=int(need(data, "grant_issue")),
            grant_comment_id=str(need(data, "grant_comment_id")),
            authorized_by=str(need(data, "authorized_by")),
            approved_sql=ApprovedSql(
                migration_sha256=str(need(sql, "migration_sha256")),
                revert_sha256=str(need(sql, "revert_sha256")),
            ),
            target=LiveTarget(
                db_name=str(need(target, "db_name")),
                db_uuid=str(need(target, "db_uuid")),
                account_id=str(need(target, "account_id")),
            ),
            plan=PlanBinding(
                forward_plan_sha256=str(need(plan, "forward_plan_sha256")),
                reverse_plan_sha256=str(need(plan, "reverse_plan_sha256")),
                window_rows=int(plan.get("window_rows", 250000)),
                forward_slices_total=int(plan.get("forward_slices_total", 0)),
            ),
            baseline=BaselineSnapshot(
                export_path=str(need(baseline, "export_path")),
                export_sha256=str(need(baseline, "export_sha256")),
                export_bytes=int(need(baseline, "export_bytes")),
                target_db_uuid=str(need(baseline, "target_db_uuid")),
                schema_version=str(need(baseline, "schema_version")),
                total_rows=int(need(baseline, "total_rows")),
                table_counts=dict(counts),
                warning_distributions=dict(warnings),
            ),
            maintenance_window=MaintenanceWindow(
                start_utc=str(need(window, "start_utc")),
                end_utc=str(need(window, "end_utc")),
                writer_freeze_attested=bool(
                    need(window, "writer_freeze_attested")),
                competing_writer=window.get("competing_writer"),
            ),
            rollback=RollbackPlan(
                bookmark=str(need(rollback, "bookmark")),
                restore_path=str(need(rollback, "restore_path")),
                restore_sha256=str(need(rollback, "restore_sha256")),
                bulk_restore=bool(rollback.get("bulk_restore", False)),
                public_release_touched=bool(
                    rollback.get("public_release_touched", False)),
            ),
            release_id=str(need(data, "release_id")),
            access_unchanged=bool(data.get("access_unchanged", True)),
        )

    @classmethod
    def load(cls, path: pathlib.Path) -> "LiveGrant":
        return cls.from_mapping(json.loads(path.read_text(encoding="utf-8")))


# --------------------------------------------------------------------------
# Authorization assertions (exact target, approved SQL, window, rollback)
# --------------------------------------------------------------------------


def serving_db_uuid() -> str:
    return rehearsal().D1_SERVING_DB_ID


def serving_db_name() -> str:
    return rehearsal().D1_SERVING_DB_NAME


def assert_phase_allowed(phase: LivePhase | str) -> LivePhase:
    """Typed phase allowlist. Unknown phases are refused, not defaulted."""
    try:
        resolved = phase if isinstance(phase, LivePhase) else LivePhase(str(phase))
    except ValueError as exc:
        raise LivePhaseRefusedError(
            f"unknown live phase {phase!r}; live phases are "
            f"{sorted(p.value for p in LIVE_PHASES)}"
        ) from exc
    return resolved


def assert_phase_executable(phase: LivePhase | str) -> LivePhase:
    """Resolve a phase; the mutating phases are gated by proof, not held.

    `apply-forward` / `apply-reverse` reach `assert_apply_authorized`, which
    refuses before any remote IO when the window, freeze, fresh export,
    bookmark or plan binding is absent. There is no always-held permission.
    """
    return assert_phase_allowed(phase)


def assert_exact_target(
    grant: LiveGrant,
    *,
    db_name: str | None = None,
    db_uuid: str | None = None,
) -> None:
    """The grant must name exactly the serving database and nothing else.

    This is the *authorization* that replaces the rehearsal's blanket scratch
    denylist for this one adapter; the rehearsal's own guard is untouched.
    """
    if grant.target.db_uuid != serving_db_uuid():
        raise LiveTargetMismatchError(
            f"grant authorizes db_uuid {grant.target.db_uuid!r} but the serving "
            f"database is {serving_db_uuid()!r}; an exact-target grant is required"
        )
    if grant.target.db_name != serving_db_name():
        raise LiveTargetMismatchError(
            f"grant authorizes db_name {grant.target.db_name!r} but the serving "
            f"database is {serving_db_name()!r}; an exact-target grant is required"
        )
    assert_account_id(grant.target.account_id)
    for candidate in (db_name, db_uuid):
        if candidate and candidate not in (grant.target.db_name, grant.target.db_uuid):
            raise LiveTargetMismatchError(
                f"requested target {candidate!r} is not the grant's exact target"
            )


def assert_baseline_binding(grant: LiveGrant) -> None:
    """A rollback snapshot captured against a different database never counts."""
    assert_exact_target(grant)
    if grant.baseline.target_db_uuid != grant.target.db_uuid:
        raise LiveTargetMismatchError(
            "rollback snapshot is stale: it binds database "
            f"{grant.baseline.target_db_uuid!r}, not the granted target "
            f"{grant.target.db_uuid!r}"
        )
    if grant.rollback.restore_sha256 and grant.rollback.restore_sha256 != grant.baseline.export_sha256:
        raise LiveAuthorizationError(
            "rollback plan restore_sha256 does not match the fresh baseline "
            "export sha256"
        )
    if grant.rollback.bulk_restore:
        raise LiveAuthorizationError(
            "rollback plan requests a bulk restore; the reviewed rollback is "
            "an exact-target bookmark + fresh-export restore, not a bulk "
            "public-release restore"
        )
    if grant.rollback.public_release_touched:
        raise LiveAuthorizationError(
            "rollback plan touches the public release; that is outside the #13 "
            "grant (no new release/R2/Access change)"
        )


def assert_approved_sql(grant: LiveGrant, repo_root: pathlib.Path | None = None) -> dict:
    """The grant's approved SQL hashes must match the on-disk migration files."""
    root = pathlib.Path(repo_root or REPO_ROOT)
    migration = root / MIGRATION_REL
    revert = root / REVERT_REL
    if not migration.exists() or not revert.exists():
        raise LiveAuthorizationError("migration/revert file missing from the repo")
    migration_sha = sha256_file(migration)
    revert_sha = sha256_file(revert)
    if migration_sha != grant.approved_sql.migration_sha256:
        raise LiveAuthorizationError(
            "migration SHA-256 mismatch: on-disk "
            f"{migration_sha} != granted {grant.approved_sql.migration_sha256}"
        )
    if revert_sha != grant.approved_sql.revert_sha256:
        raise LiveAuthorizationError(
            "revert SHA-256 mismatch: on-disk "
            f"{revert_sha} != granted {grant.approved_sql.revert_sha256}"
        )
    return {"migration_sha256": migration_sha, "revert_sha256": revert_sha}


def assert_window_open(grant: LiveGrant, at: dt.datetime | None = None) -> None:
    if grant.maintenance_window.competing_writer:
        raise LiveAuthorizationError(
            "grant records a competing writer "
            f"{grant.maintenance_window.competing_writer!r}; refusing to run"
        )
    if not grant.maintenance_window.writer_freeze_attested:
        raise LiveAuthorizationError(
            "grant does not attest a single-writer freeze; refusing to run"
        )
    if not grant.maintenance_window.is_open(at):
        raise LiveAuthorizationError(
            "maintenance window is not open "
            f"({grant.maintenance_window.start_utc} .. "
            f"{grant.maintenance_window.end_utc})"
        )


# --------------------------------------------------------------------------
# Exact-target wrangler runner (own allowlist; harness guard untouched)
# --------------------------------------------------------------------------


class LiveCommandJournal:
    """Journal for the live adapter with its own canonical phase allowlist.

    Mirrors the reviewed `CommandJournal` discipline (no stray phases, secrets
    scrubbed) without inheriting the scratch-only phase tuple.
    """

    def __init__(self, workspace: pathlib.Path):
        self.path = workspace / "receipts" / "command-journal.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, *, phase: str, argv: Sequence[str] | None,
               exit_code: int | None, wall_seconds: float | None,
               note: str = "") -> None:
        if phase not in {p.value for p in LIVE_PHASES}:
            raise ValueError(f"journal phase {phase!r} is not a live phase")
        rh = rehearsal()
        entry = {
            "ts_utc": now_iso(),
            "phase": phase,
            "argv": list(argv) if argv else None,
            "exit_code": exit_code,
            "wall_seconds": round(wall_seconds, 2) if wall_seconds else wall_seconds,
            "note": rh.scrub(note) if note else "",
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")


def assert_no_forbidden_fragments(argv: Sequence[str]) -> None:
    """Refuse deploy/r2/worker-version mutations without the harness denylist."""
    rh = rehearsal()
    lowered = [str(a).lower() for a in argv]
    for arg in lowered:
        for token in rh.FORBIDDEN_ARGV_TOKENS:
            if token in arg:
                raise LiveAuthorizationError(
                    f"forbidden command fragment {token!r} in live argv"
                )
    for arg in lowered:
        if arg in rh.FORBIDDEN_STANDALONE_TOKENS:
            raise LiveAuthorizationError(
                f"forbidden standalone token {arg!r} in live argv"
            )


#: Value-taking flags of a `wrangler d1` argv (mirrors the reviewed parser).
_VALUE_FLAGS = {"--file", "-f", "--command", "-c", "--config", "--output",
                "--persist-to", "--preview", "--env", "--name"}

#: `wrangler d1 time-travel` sub-verbs; the db token is the second positional.
_TIME_TRAVEL_SUBVERBS = {"info", "restore"}

#: Verbs that accept `--remote`. This is the reviewed rehearsal set
#: exactly (`_REMOTE_CAPABLE_VERBS` in `remote_d1_rehearsal.py`).
#: `time-travel` is deliberately absent: `info`/`restore` are remote-only
#: verbs that reject `--remote` on Wrangler 4.147
#: (`ERROR Unknown argument: remote`), so adding it would break the pinned
#: bookmark lookup in the captain's pipeline.
LIVE_REMOTE_CAPABLE_VERBS = frozenset(
    {"execute", "export", "migrations"})


def live_target_tokens(argv: Sequence[str]) -> list[str]:
    """D1 target tokens of a `wrangler d1` argv, using the reviewed parser.

    `time-travel` sub-verbs (`info`/`restore`) are stripped here: the reviewed
    scratch parser only knows `migrations` sub-verbs, so without this
    `wrangler d1 time-travel info <db>` would look like two targets and the
    read-only bookmark lookup would be wrongly refused.
    """
    rh = rehearsal()
    if len(argv) < 3 or argv[0] != "wrangler" or argv[1] != "d1":
        return []
    if argv[2].lower() == "time-travel":
        cleaned: list[str] = []
        i = 3
        subverb_seen = False
        while i < len(argv):
            tok = argv[i]
            low = str(tok).lower()
            if low in _VALUE_FLAGS:
                i += 2
                continue
            if str(tok).startswith("--"):
                i += 1
                continue
            if not subverb_seen and low in _TIME_TRAVEL_SUBVERBS:
                subverb_seen = True
                i += 1
                continue
            cleaned.append(tok)
            i += 1
        return [t for t in cleaned if t]
    return rh._d1_target_tokens(list(argv))


def assert_grant_target_argv(argv: Sequence[str], grant: LiveGrant) -> None:
    """Every D1 target token must be the grant's exact target; a foreign UUID
    anywhere in the argv is refused (defense in depth)."""
    assert_no_forbidden_fragments(argv)
    if len(argv) < 2 or argv[0] != "wrangler" or argv[1] != "d1":
        return
    verb = argv[2].lower()
    if verb not in LIVE_ALLOWED_VERBS:
        raise LiveAuthorizationError(
            f"wrangler d1 verb {verb!r} is not live-authorized "
            f"(allowed: {sorted(LIVE_ALLOWED_VERBS)})"
        )
    allowed = {grant.target.db_name, grant.target.db_uuid}
    targets = live_target_tokens(argv)
    if not targets:
        raise LiveAuthorizationError("no D1 target token in live argv")
    for token in targets:
        if token not in allowed:
            raise LiveTargetMismatchError(
                f"live argv target {token!r} is not the grant's exact target"
            )
    for token in argv:
        if token in allowed:
            continue
        for foreign in UUID_RE.findall(str(token)):
            if foreign == grant.target.db_uuid:
                continue
            raise LiveTargetMismatchError(
                f"live argv mentions foreign database id {foreign!r}"
            )


@dataclass
class LiveWranglerResult:
    argv: list[str]
    exit_code: int
    stdout: str
    stderr: str
    wall_seconds: float


class LiveWranglerRunner:
    """Runs `wrangler d1` against exactly the granted target.

    Reuses the reviewed harness's env construction, XDG isolation, subprocess
    runner and scrubber; supplies its own exact-target allowlist instead of the
    scratch creation receipt.
    """

    def __init__(
        self,
        *,
        grant: LiveGrant,
        workspace: pathlib.Path,
        env: dict[str, str],
        cwd: str,
        config_path: pathlib.Path,
        journal: LiveCommandJournal | None = None,
        phase: str = LivePhase.PREFLIGHT.value,
        runner: Callable[..., Any] | None = None,
        scope: str = "write",
    ):
        self.grant = grant
        self.workspace = workspace
        self.env = env
        self.cwd = cwd
        self.config_path = config_path
        self.journal = journal
        self.phase = phase
        self._runner = runner or rehearsal().default_runner
        self.scope = scope
        #: The Cloudflare front door this runner is scoped to. `cf run read`
        #: for read-only phases; the repository's workers-deploy capability
        #: for the reviewed writes.
        self.front_door = (f"cf run {LIVE_READ_JOB}" if scope == "read"
                           else f"cf run {LIVE_WRITE_JOB}")
        # The one explicit typed guard the reviewed core calls for the live
        # target. It is the adapter's own allowlist; the rehearsal's scratch
        # central guards are untouched and never see this runner.
        self.guard: Callable[[Sequence[str]], None] = (
            lambda argv: assert_grant_target_argv(list(argv), self.grant))

    def _argv(self, phase_args: Sequence[str], *, remote: bool) -> list[str]:
        argv = ["wrangler", "d1", *phase_args]
        verb = phase_args[0].lower() if phase_args else ""
        if remote and verb in LIVE_REMOTE_CAPABLE_VERBS:
            argv.append("--remote")
        argv += ["-c", str(self.config_path)]
        return argv

    def run(
        self,
        phase_args: Sequence[str],
        *,
        remote: bool = True,
        timeout: int | None = None,
    ) -> LiveWranglerResult:
        argv = self._argv(phase_args, remote=remote)
        assert_grant_target_argv(argv, self.grant)
        if str(self.config_path) not in argv:
            raise LiveAuthorizationError("live runner requires the target config")
        res = self._runner(argv, self.env, self.cwd, timeout=timeout)
        if self.journal is not None:
            self.journal.record(
                phase=self.phase, argv=res.argv, exit_code=res.exit_code,
                wall_seconds=res.wall_seconds,
            )
        rh = rehearsal()
        return LiveWranglerResult(
            argv=list(res.argv),
            exit_code=res.exit_code,
            stdout=rh.scrub(res.stdout),
            stderr=rh.scrub(res.stderr),
            wall_seconds=res.wall_seconds,
        )

    def executor(
        self, argv: Sequence[str], env: dict[str, str], cwd: str,
        timeout: int | None = None,
    ):
        """Runner-protocol adapter for the reviewed core execution path.

        The reviewed `run_wrangler_d1` builds the full argv and calls this as
        its runner; the argv is re-checked against the grant here, so the
        typed guard is enforced even if a reviewed call site ever forgets it.
        """
        self.guard(list(argv))
        res = self._runner(list(argv), env, cwd, timeout=timeout)
        if self.journal is not None:
            self.journal.record(
                phase=self.phase, argv=res.argv, exit_code=res.exit_code,
                wall_seconds=res.wall_seconds)
        rh = rehearsal()
        return rh.RunResult(
            argv=list(res.argv), exit_code=res.exit_code,
            stdout=rh.scrub(res.stdout), stderr=rh.scrub(res.stderr),
            wall_seconds=res.wall_seconds)


def build_live_env(workspace: pathlib.Path) -> tuple[dict[str, str], dict]:
    """Credentials from the project .env only, ambient excluded (reused)."""
    rh = rehearsal()
    project_env = rh.parse_env_file(rh.WORKER_TOKEN_SOURCE_ENV)
    env, audit = rh.build_env(project_env, dict(os.environ))
    audit["xdg_isolation"] = rh.apply_xdg_isolation(env, workspace)
    audit["credential_scope"] = LIVE_WRITE_JOB
    return env, audit


def build_readonly_env(workspace: pathlib.Path) -> tuple[dict[str, str], dict]:
    """Read-scoped credentials through the `cf run read` front door.

    The project's workers-deploy (write) token is deliberately NOT loaded.
    The `wrangler` shim honours `CF_WRANGLER_JOB`, so setting it to `read`
    routes every `wrangler d1` read through `cf run read -- <wrangler>`
    (the exact capability scope the preprod review asked for).
    """
    rh = rehearsal()
    base = {
        k: v for k, v in os.environ.items()
        if k not in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
                     "CLOUDFLARE_API_KEY", "CLOUDFLARE_EMAIL")
    }
    base["CF_WRANGLER_JOB"] = LIVE_READ_JOB
    audit = {
        "source": "cf run read front door; no ambient/write token loaded",
        "credential_scope": LIVE_READ_JOB,
        "write_token_loaded": False,
    }
    audit["xdg_isolation"] = rh.apply_xdg_isolation(base, workspace)
    return base, audit


def runner_query(runner: "LiveWranglerRunner", sql: str, *,
                 timeout: int = 600) -> list[dict]:
    """One read/execute statement through the guarded exact-target runner.

    Uses the reviewed JSON shape (`[{"results": [...], "success": true}]`).
    """
    res = runner.run(
        ["execute", runner.grant.target.db_name, "-y", "--json",
         "--command", sql], timeout=timeout)
    if res.exit_code != 0:
        detail = res.stderr[-400:] or res.stdout[-400:] or "(empty)"
        raise LiveGateFailure(
            f"live query failed ({res.exit_code}): {detail}")
    payload = json.loads(res.stdout[res.stdout.find("["):])
    return payload[0]["results"] if isinstance(payload, list) else payload["results"]


def write_live_config(
    workspace: pathlib.Path, grant: LiveGrant
) -> pathlib.Path:
    """Deployment-local, untracked config for the granted target only.

    Same no-deploy-surface shape as the scratch config (no routes, no R2,
    workers_dev/preview_urls false) but bound to the granted database. It is
    written outside the repo and is never committed.
    """
    assert_exact_target(grant)
    config_path = workspace / "live" / "wrangler.live.jsonc"
    migrations_dir = (REPO_ROOT / MIGRATION_REL).parent.resolve()
    config = {
        "name": "foipop-public-worker-live-adoption",
        "$schema": "node_modules/wrangler/config-schema.json",
        "compatibility_date": "2026-07-04",
        "workers_dev": False,
        "preview_urls": False,
        "d1_databases": [
            {
                "binding": "DB",
                "database_name": grant.target.db_name,
                "database_id": grant.target.db_uuid,
                "migrations_dir": str(migrations_dir),
            }
        ],
    }
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(config, indent=2) + "\n"
        + "\n// Deployment-local live-adoption config; untracked; no "
        "R2/routes/deploy surface.\n",
        encoding="utf-8",
    )
    checks = live_config_semantics(config_path.read_text(encoding="utf-8"), grant)
    if not checks["all_semantic_checks_pass"]:
        raise LiveAuthorizationError(
            f"live config failed semantic checks: {checks['checks']}")
    return config_path


def live_config_semantics(config_text: str, grant: LiveGrant) -> dict:
    """No-deploy-surface checks for the live config (JSON-parsed)."""
    rh = rehearsal()
    parsed = rh.parse_wrangler_config_text(config_text)
    d1_list = parsed.get("d1_databases") or []
    checks = {
        "parses_as_json": True,
        "no_routes_key": "routes" not in parsed,
        "no_r2_buckets_key": "r2_buckets" not in parsed,
        "no_main_script": not (parsed.get("main") or parsed.get("script")),
        "workers_dev_false": parsed.get("workers_dev") is False,
        "preview_urls_false": parsed.get("preview_urls") is False,
        "single_d1_database": len(d1_list) == 1,
        "d1_target_matches_grant": bool(d1_list) and {
            d1_list[0].get("database_name") == grant.target.db_name,
            d1_list[0].get("database_id") == grant.target.db_uuid,
        } == {True},
    }
    checks["all_semantic_checks_pass"] = all(bool(v) for v in checks.values())
    return {"checks": checks, "all_semantic_checks_pass":
            checks["all_semantic_checks_pass"],
            "parsed_summary": {"top_level_keys": sorted(parsed)}}


# --------------------------------------------------------------------------
# Plan build (reviews planner imported verbatim) + content addressing
# --------------------------------------------------------------------------


def forward_plan_path(workspace: pathlib.Path) -> pathlib.Path:
    return workspace / "live" / "forward-split-plan.json"


def reverse_plan_path(workspace: pathlib.Path) -> pathlib.Path:
    return workspace / "live" / "reverse-split-plan.json"


def _force_plan_path(workspace: pathlib.Path, kind: str) -> pathlib.Path:
    """The reviewed `write_plan` writes under `<workspace>/scratch/`; keep the
    reviewed layout exactly (no adapter-specific rewriting)."""
    rh = rehearsal()
    return rh.plan_file_path(workspace, kind)


def build_forward_plan(
    grant: LiveGrant,
    workspace: pathlib.Path,
    *,
    bounds: Mapping[str, tuple[int, int]] | None = None,
    window_rows: int | None = None,
    source_sha256: str | None = None,
    query_fn: Callable[[str], list[dict]] | None = None,
) -> dict:
    """Build the content-addressed forward plan with the reviewed planner.

    This is the proven split path: `build_forward_slices` is imported
    unchanged, so the slice packaging and the gate ordering (copy-validation
    before drops, final-validation before the version marker and bookkeeping)
    are identical to the full-volume rehearsal. The raw one-shot batch is not
    reachable from this adapter.

    Windowing is load-bearing: when `query_fn` (a read-only probe) is given,
    the source rowid bounds are collected exactly the way the reviewed runner
    collects them, so a live plan reproduces the proven 135-slice packaging.
    """
    rh = rehearsal()
    assert_exact_target(grant)
    window_rows = window_rows or grant.plan.window_rows
    migration = REPO_ROOT / MIGRATION_REL
    if source_sha256 is None:
        source_sha256 = sha256_file(migration)
    if source_sha256 != grant.approved_sql.migration_sha256:
        raise LiveAuthorizationError("plan source is not the granted migration")
    if query_fn is not None and bounds is None:
        bounds = collect_readonly_bounds(query_fn, migration)
        if not bounds:
            raise LiveGateFailure(
                "read-only bounds collection returned no bounds; windowing is "
                "load-bearing, aborting the plan")
    out_dir = workspace / "scratch" / "forward-slices"
    slices = rh.build_forward_slices(
        migration, out_dir, dict(bounds or {}), window_rows)
    # write_plan hashes every slice file; the returned plan is the content-
    # addressed artifact the grant pins.
    plan = rh.write_plan(
        "forward-split", workspace=workspace,
        source_sha256=source_sha256,
        harness_sha256=sha256_file(REHEARSAL_PATH),
        receipt=grant.target, window_rows=window_rows, slices=slices,
    )
    return plan


def build_reverse_plan(
    grant: LiveGrant,
    workspace: pathlib.Path,
    *,
    bounds: Mapping[str, tuple[int, int, int]] | None = None,
    window_rows: int | None = None,
    source_sha256: str | None = None,
) -> dict:
    """Build the content-addressed reverse plan with the reviewed planner."""
    rh = rehearsal()
    assert_exact_target(grant)
    window_rows = window_rows or grant.plan.window_rows
    revert = REPO_ROOT / REVERT_REL
    if source_sha256 is None:
        source_sha256 = sha256_file(revert)
    if source_sha256 != grant.approved_sql.revert_sha256:
        raise LiveAuthorizationError("plan source is not the granted revert")
    out_dir = workspace / "scratch" / "reverse-slices"
    slices = rh.build_reverse_slices(
        revert, out_dir, dict(bounds or {}), window_rows)
    plan = rh.write_plan(
        "reverse-split", workspace=workspace,
        source_sha256=source_sha256,
        harness_sha256=sha256_file(REHEARSAL_PATH),
        receipt=grant.target, window_rows=window_rows, slices=slices,
    )
    return plan


def plan_sha256(workspace: pathlib.Path, kind: str) -> str:
    path = _force_plan_path(workspace, kind)
    if not path.exists():
        raise LivePlanDriftError(f"no plan written at {path}")
    return sha256_file(path)


def plan_content_digest(plan: Mapping[str, Any]) -> str:
    """Stable content address of a plan, excluding wall-clock/harness fields.

    Two builds from the same migration, target, bounds and window produce the
    same digest even though `write_plan` stamps `written_at_utc` and the
    harness SHA moves with the repo. This is the value the grant pins.
    """
    entries: list[list[Any]] = []
    for s in plan.get("slices", []):
        if s.get("kind") == "gate":
            entries.append(["gate", s.get("gate")])
        else:
            entries.append([s.get("kind"), s.get("file"), s.get("sha256"),
                            s.get("window")])
    payload = {
        "kind": plan.get("kind"),
        "source_sha256": plan.get("source_sha256"),
        "window_rows": plan.get("window_rows"),
        "target": plan.get("target"),
        "slices": entries,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def plan_content_sha256(workspace: pathlib.Path, kind: str) -> str:
    path = _force_plan_path(workspace, kind)
    if not path.exists():
        raise LivePlanDriftError(f"no plan written at {path}")
    return plan_content_digest(json.loads(path.read_text(encoding="utf-8")))


def assert_forward_plan_bound(
    grant: LiveGrant, workspace: pathlib.Path, *, require_granted: bool = True
) -> str:
    """The forward plan's content address must match the granted SHA-256."""
    digest = plan_content_sha256(workspace, "forward-split")
    if require_granted and digest != grant.plan.forward_plan_sha256:
        raise LivePlanDriftError(
            "forward plan content address mismatch: built "
            f"{digest} != granted {grant.plan.forward_plan_sha256}"
        )
    return digest


def collect_readonly_bounds(
    query_fn: Callable[[str], list[dict]], migration_path: pathlib.Path
) -> dict[str, tuple[int, int]]:
    """Read-only MIN(rowid)/COUNT bounds for every copy/preimage source.

    Mirrors the reviewed runner's candidate logic (original name first, then
    the renamed name) but only ever issues read-only SQL. `query_fn` returns
    the `results` rows for a SELECT.

    An empty source table is legitimate and needs no rowid windowing. The
    earlier fall-through queried the not-yet-created `__mig_20260827` name
    after an empty original and aborted the read-only bounds collection on the
    serving database (`no such table`, 2026-10-08 window fix). A source that
    answers the read is taken as present (empty or not); a read that raises
    for an absent table moves on to the renamed candidate.
    """
    rh = rehearsal()
    stmts = rh.parse_sql_statements(pathlib.Path(migration_path).read_text())
    names: list[str] = []
    for s in stmts:
        if rh.classify_migration_statement(s) in ("copy", "preimage"):
            m = re.search(rh.RAW_FROM_RE, s, re.IGNORECASE)
            if m and m.group(1) not in names:
                names.append(m.group(1))
    bounds: dict[str, tuple[int, int]] = {}
    for name in names:
        original = (name[: -len(rh.RENAME_SUFFIX)]
                    if name.endswith(rh.RENAME_SUFFIX) else name)
        for candidate in (original, name):
            try:
                rows = query_fn(
                    f'SELECT MIN(rowid) lo, COUNT(*) c FROM "{candidate}"')
            except Exception as exc:
                # Only an absent source permits the renamed fallback. Auth,
                # transport and other probe failures must abort preflight.
                if "no such table" not in str(exc).lower():
                    raise
                continue
            if rows and rows[0].get("lo") is not None and int(rows[0]["c"]):
                bounds[name] = (int(rows[0]["lo"]), int(rows[0]["c"]))
            # The source answered (possibly empty): never fall through to a
            # renamed table that is absent before the migration runs.
            break
        else:
            raise LiveGateFailure(f"no readable source table for {name}")
    return bounds


def assert_plan_gate_order(plan: Mapping[str, Any]) -> dict:
    """Prove the held-write ordering before anything can run.

    copy-validation must precede every drop; final-validation must precede the
    version marker (`misc`) and the `d1_migrations` bookkeeping insert.
    """
    kinds = [s.get("kind") for s in plan.get("slices", [])]
    gates = [s.get("gate") for s in plan.get("slices", []) if s.get("kind") == "gate"]
    non_gate = [s for s in plan.get("slices", []) if s.get("kind") != "gate"]
    checks = {
        "has_copy_validation_gate": "copy-validation" in gates,
        "has_final_validation_gate": "final-validation" in gates,
        "packaged_as_slices": len(non_gate) > 1,
        "drops_one_statement_per_slice": all(
            len(s.get("statements") or []) == 1
            for s in non_gate if s.get("kind") == "drop"
        ),
    }
    if checks["has_copy_validation_gate"]:
        gate_idx = next(i for i, s in enumerate(plan["slices"])
                        if s.get("kind") == "gate"
                        and s.get("gate") == "copy-validation")
        drop_idxs = [i for i, s in enumerate(plan["slices"])
                     if s.get("kind") == "drop"]
        checks["drops_after_copy_gate"] = all(i > gate_idx for i in drop_idxs)
    else:
        checks["drops_after_copy_gate"] = False
    if checks["has_final_validation_gate"]:
        final_idx = next(i for i, s in enumerate(plan["slices"])
                         if s.get("kind") == "gate"
                         and s.get("gate") == "final-validation")
        tail_idxs = [i for i, s in enumerate(plan["slices"])
                     if s.get("kind") in ("misc", "bookkeeping")]
        checks["marker_after_final_gate"] = all(i > final_idx for i in tail_idxs)
    else:
        checks["marker_after_final_gate"] = False
    checks["all_checks_pass"] = all(
        bool(v) for k, v in checks.items() if k != "all_checks_pass")
    if not checks["all_checks_pass"]:
        raise LiveGateFailure(
            f"forward plan gate ordering failed: {checks} (kinds={kinds})")
    return checks


def assert_reverse_plan_gate_order(plan: Mapping[str, Any]) -> dict:
    """Prove the reviewed rollback ordering before anything can run.

    The `validate-backfill` gate (which re-verifies the original legacy values
    and indexes in their columns) must precede EVERY preimage-table drop and
    index drop. Missing the gate or a drop before it fails closed.
    """
    gates = [s.get("gate") for s in plan.get("slices", [])
             if s.get("kind") == "gate"]
    # Only the preimage TABLE drops (`drop`) are gated by validate-backfill.
    # `drop_index` slices re-widen the public indexes and legitimately precede
    # the preimage drops; they are not preimage data.
    drop_idxs = [i for i, s in enumerate(plan.get("slices", []))
                 if s.get("kind") == "drop"]
    checks = {
        "has_validate_backfill_gate": "validate-backfill" in gates,
        "has_preimage_drops": bool(drop_idxs),
    }
    if checks["has_validate_backfill_gate"]:
        gate_idx = next(i for i, s in enumerate(plan["slices"])
                        if s.get("kind") == "gate"
                        and s.get("gate") == "validate-backfill")
        checks["drops_after_backfill_gate"] = all(
            i > gate_idx for i in drop_idxs)
    else:
        checks["drops_after_backfill_gate"] = False
    checks["all_checks_pass"] = all(
        bool(v) for k, v in checks.items() if k != "all_checks_pass")
    if not checks["all_checks_pass"]:
        raise LiveGateFailure(
            f"reverse plan gate ordering failed: {checks}")
    return checks


# --------------------------------------------------------------------------
# Read-only D1 probes (product API; injectable; never writes)
# --------------------------------------------------------------------------


@dataclass
class ReadOnlyD1Client:
    account_id: str
    db_uuid: str
    token: str = ""
    getter: Callable[[str, str], tuple[int, dict]] | None = None
    poster: Callable[[str, str, dict], tuple[int, dict]] | None = None
    #: When set, queries run through the guarded read-scoped `wrangler` runner
    #: (the `cf run read` front door) instead of a bearer token.
    runner: "LiveWranglerRunner | None" = None

    def target_get(self) -> dict:
        if self.runner is not None:
            res = self.runner.run(
                ["info", self.runner.grant.target.db_name, "--json"])
            body = self._parse_stdout(res)
            info = body.get("result") or body or {}
            return {
                "status": 200 if res.exit_code == 0 else res.exit_code,
                "api_success": res.exit_code == 0,
                "name": info.get("name"),
                "uuid": info.get("uuid"),
            }
        rh = rehearsal()
        getter = self.getter or rh.rest_get_json
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}"
            f"/d1/database/{self.db_uuid}"
        )
        status, body = getter(url, self.token)
        info = body.get("result") or {}
        return {
            "status": status,
            "api_success": bool(body.get("success")),
            "name": info.get("name"),
            "uuid": info.get("uuid"),
        }

    @staticmethod
    def _parse_stdout(res) -> dict:
        text = res.stdout or ""
        start = text.find("[")
        brace = text.find("{")
        if brace >= 0 and (start < 0 or brace < start):
            # `wrangler d1 time-travel info <db> --json` prints a top-level
            # JSON OBJECT (`{"bookmark": "..."}`), not an array-wrapped
            # result. Accept that shape too, otherwise the read-only rollback
            # bookmark is silently lost (2026-10-08 CLI-receipt fix, B5).
            try:
                payload = json.loads(text[brace:])
            except json.JSONDecodeError:
                return {}
            return payload if isinstance(payload, dict) else {}
        if start < 0:
            return {}
        try:
            payload = json.loads(text[start:])
        except json.JSONDecodeError:
            return {}
        if isinstance(payload, list) and payload:
            return payload[0]
        return payload if isinstance(payload, dict) else {}

    def query(self, sql: str) -> dict:
        if self.runner is not None:
            rows = runner_query(self.runner, sql)
            return {
                "sql_head": sql[:200],
                "status": 200,
                "api_success": True,
                "rows": rows,
                "rows_read": None,
                "rows_written": None,
                "bookmark": None,
            }
        rh = rehearsal()
        poster = self.poster or rh.rest_post_json
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}"
            f"/d1/database/{self.db_uuid}/query"
        )
        status, body = poster(url, self.token, {"sql": sql})
        first = (body.get("result") or [{}])[0]
        meta = first.get("meta", {}) if isinstance(first, dict) else {}
        return {
            "sql_head": sql[:200],
            "status": status,
            "api_success": bool(body.get("success")),
            "rows": first.get("results") if isinstance(first, dict) else None,
            "rows_read": meta.get("rows_read"),
            "rows_written": meta.get("rows_written"),
            "bookmark": meta.get("bookmark") or meta.get("session_bookmark"),
        }


# Legacy/warning columns that must be preserved verbatim by the migration,
# expressed as distribution fingerprints over the pre-migration shape.
WARNING_SQL = {
    "pages.public_warning":
        "SELECT public_warning, COUNT(*) c FROM pages GROUP BY 1 ORDER BY 1",
    "pages.quote_safe":
        "SELECT quote_safe, COUNT(*) c FROM pages GROUP BY 1 ORDER BY 1",
    "pages.ocr_quality":
        "SELECT ocr_quality, COUNT(*) c FROM pages GROUP BY 1 ORDER BY 1",
    "region_representations.quote_safety":
        "SELECT quote_safety, COUNT(*) c FROM region_representations "
        "GROUP BY 1 ORDER BY 1",
    "documents.public_status":
        "SELECT public_status, COUNT(*) c FROM documents GROUP BY 1 ORDER BY 1",
    "cleanup_queue.status":
        "SELECT status, COUNT(*) c FROM cleanup_queue GROUP BY 1 ORDER BY 1",
}


def warning_distributions(query_fn: Callable[[str], list[dict]]) -> dict:
    out: dict[str, Any] = {}
    for label, sql in WARNING_SQL.items():
        try:
            rows = query_fn(sql)
            out[label] = sorted(
                [str(r.get("public_warning", r.get("quote_safe",
                 r.get("ocr_quality", r.get("quote_safety",
                 r.get("public_status", r.get("status"))))))),
                 int(r.get("c", 0))] for r in rows)
        except Exception as exc:  # noqa: BLE001 - receipted per label
            out[label] = f"error: {str(exc)[:200]}"
    return out


def readonly_snapshot(
    grant: LiveGrant, client: ReadOnlyD1Client
) -> dict:
    """Read-only schema + counts + bookmark read, bound to the granted uuid."""
    assert_exact_target(grant)
    target = client.target_get()
    target_matches = target.get("uuid") == grant.target.db_uuid
    schema_rows = client.query(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table','index') "
        "ORDER BY name"
    )
    version_rows = client.query(
        "SELECT schema_value FROM site_schema_info WHERE schema_key="
        "'public_d1_schema_version'"
    )
    counts: dict[str, int] = {}
    failures: list[str] = []
    for table in sorted(grant.baseline.table_counts):
        try:
            res = client.query(f'SELECT COUNT(*) AS n FROM "{table}"')
            counts[table] = int(res["rows"][0]["n"])
        except Exception as exc:  # noqa: BLE001 - receipted per table
            failures.append(f"{table}: {exc}")
    live_version = None
    try:
        live_version = (version_rows.get("rows") or [{}])[0].get("schema_value")
    except Exception:  # noqa: BLE001
        live_version = None
    counts_match = bool(grant.baseline.table_counts) and all(
        counts.get(t) == grant.baseline.table_counts[t]
        for t in grant.baseline.table_counts if t in counts
    ) and set(counts) == set(grant.baseline.table_counts)
    warnings_live = warning_distributions(
        lambda sql: (client.query(sql).get("rows") or []))
    warnings_expected = dict(grant.baseline.warning_distributions)
    warnings_match = bool(warnings_expected) and all(
        warnings_live.get(k) == v for k, v in warnings_expected.items())
    return {
        "target": target,
        "target_matches_grant": target_matches,
        "schema_object_count": len(schema_rows.get("rows") or []),
        "live_schema_version": live_version,
        "expected_schema_version": grant.baseline.schema_version,
        "schema_version_matches": live_version == grant.baseline.schema_version,
        "live_counts": counts,
        "count_failures": failures,
        "counts_match_baseline": counts_match,
        "warning_distributions_live": warnings_live,
        "warnings_match_baseline": warnings_match,
        "bookmark": schema_rows.get("bookmark") or version_rows.get("bookmark"),
        "read_only": True,
    }


def product_native_identity(
    grant: LiveGrant,
    *,
    script_name: str,
    settings_json: dict | None,
    deployments_json: dict | None,
    version_bindings: list[dict],
    health_json: dict | None,
) -> dict:
    """Reuse the read-only deployment identity audit's pure evaluator.

    Verifies the active percentage-weighted version, its D1/R2/release
    bindings, and the runtime `/health` release pointer against the grant.
    Fails closed on shape-broken payloads.
    """
    idn = identity()
    checks, ok = idn.evaluate_identity(
        script_found=bool(settings_json and settings_json.get("success")),
        deployments_json=deployments_json,
        version_bindings=version_bindings,
        health_json=health_json,
        script_name=script_name,
    )
    bindings = idn.binding_map(version_bindings or [])
    db_binding = bindings.get("DB", {})
    release_binding = bindings.get("PUBLIC_RELEASE_ID", {})
    release_text = str(release_binding.get("text") or "")
    exact = {
        "d1_binding_is_granted_target":
            db_binding.get("database_id") == grant.target.db_uuid,
        "release_binding_is_granted_release": release_text == grant.release_id,
    }
    return {
        "checks": checks,
        "identity_ok": ok,
        "exact_target_checks": exact,
        "all_ok": ok and all(exact.values()),
    }


# --------------------------------------------------------------------------
# Preflight
# --------------------------------------------------------------------------


def _check(name: str, ok: bool | None, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": detail}


def preflight(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    repo_root: pathlib.Path | None = None,
    at: dt.datetime | None = None,
    require_window: bool = False,
    d1_client: ReadOnlyD1Client | None = None,
    identity_payloads: Mapping[str, Any] | None = None,
    bounds: Mapping[str, tuple[int, int]] | None = None,
) -> dict:
    """Read-only/local preflight. Never writes; remote probes are optional and
    injected."""
    root = pathlib.Path(repo_root or REPO_ROOT)
    workspace = pathlib.Path(workspace)
    checks: list[dict] = []

    target_ok = True
    try:
        assert_exact_target(grant)
    except LiveAdoptionError as exc:
        target_ok = False
        checks.append(_check("exact_target", False, str(exc)))
    if target_ok:
        checks.append(_check(
            "exact_target", True,
            f"grant target is the serving database {grant.target.db_uuid}"))

    try:
        assert_baseline_binding(grant)
        checks.append(_check(
            "baseline_binding", True,
            "rollback snapshot binds the granted target and matches the "
            "rollback restore hash"))
    except LiveAdoptionError as exc:
        checks.append(_check("baseline_binding", False, str(exc)))

    try:
        approved = assert_approved_sql(grant, root)
        checks.append(_check(
            "approved_sql", True,
            f"migration {approved['migration_sha256'][:12]}… and revert "
            f"{approved['revert_sha256'][:12]}… match the grant"))
    except LiveAdoptionError as exc:
        checks.append(_check("approved_sql", False, str(exc)))

    # Rollback snapshot file present and hash-matching (if on local disk).
    export_path = pathlib.Path(grant.baseline.export_path).expanduser()
    if export_path.exists():
        sha = sha256_file(export_path)
        checks.append(_check(
            "baseline_export_present",
            sha == grant.baseline.export_sha256,
            f"{export_path} sha256 {sha} vs granted "
            f"{grant.baseline.export_sha256}",
        ))
    else:
        checks.append(_check(
            "baseline_export_present", None,
            f"fresh export not prepared yet at {export_path} "
            "(read-only export phase)"))

    free = disk_free_bytes(workspace)
    required = required_export_free_bytes(grant)
    checks.append(_check(
        "disk_headroom",
        free >= required,
        f"{free} bytes free >= {required} required "
        "(32 GiB reserve + baseline export + 10 GiB local restore)",
    ))

    window_open = grant.maintenance_window.is_open(at)
    checks.append(_check(
        "maintenance_window",
        True if window_open else (False if require_window else None),
        f"window {grant.maintenance_window.start_utc} .. "
        f"{grant.maintenance_window.end_utc} open={window_open}",
    ))
    if grant.maintenance_window.competing_writer:
        checks.append(_check(
            "writer_freeze", False,
            f"competing writer recorded: "
            f"{grant.maintenance_window.competing_writer!r}"))
    elif grant.maintenance_window.writer_freeze_attested:
        checks.append(_check(
            "writer_freeze", True,
            "single-writer freeze attested in the grant"))
    else:
        checks.append(_check(
            "writer_freeze", None,
            "single-writer freeze not yet attested (captured at the window)"))

    # Plan content address: build fresh with the same read-only bounds the
    # apply will use and compare to the grant. Without `bounds` this rebuilds
    # the un-windowed plan and would report a false drift on a windowed apply
    # (2026-10-08 window fix).
    try:
        plan = build_forward_plan(grant, workspace, source_sha256=sha256_file(
            root / MIGRATION_REL), bounds=bounds)
        checks.append(_check(
            "forward_plan_gate_order", True,
            str(assert_plan_gate_order(plan))))
        digest = plan_content_sha256(workspace, "forward-split")
        granted_plan = grant.plan.forward_plan_sha256
        checks.append(_check(
            "forward_plan_content_address",
            (not granted_plan) or digest == granted_plan,
            f"built {digest} vs granted {granted_plan or '(unset)'}",
        ))
    except LiveAdoptionError as exc:
        checks.append(_check("forward_plan_gate_order", False, str(exc)))

    if d1_client is not None:
        try:
            snap = readonly_snapshot(grant, d1_client)
            checks.append(_check(
                "d1_readonly_snapshot",
                bool(snap["target_matches_grant"]
                     and snap["schema_version_matches"]
                     and snap["counts_match_baseline"]
                     and snap["warnings_match_baseline"]),
                f"target_match={snap['target_matches_grant']} "
                f"schema={snap['live_schema_version']} "
                f"counts_match={snap['counts_match_baseline']} "
                f"warnings_match={snap['warnings_match_baseline']} "
                f"bookmark={snap['bookmark']!r}",
            ))
        except LiveAdoptionError as exc:
            checks.append(_check("d1_readonly_snapshot", False, str(exc)))
    else:
        checks.append(_check(
            "d1_readonly_snapshot", None,
            "no read-only D1 probe injected (preparation)"))

    if identity_payloads is not None:
        report = product_native_identity(
            grant,
            script_name=identity_payloads.get("script_name", ""),
            settings_json=identity_payloads.get("settings_json"),
            deployments_json=identity_payloads.get("deployments_json"),
            version_bindings=identity_payloads.get("version_bindings") or [],
            health_json=identity_payloads.get("health_json"),
        )
        checks.append(_check(
            "product_native_identity", report["all_ok"],
            f"identity_ok={report['identity_ok']} "
            f"exact={report['exact_target_checks']}"))
    else:
        checks.append(_check(
            "product_native_identity", None,
            "no product-native read injected (preparation)"))

    blocking = [c for c in checks if c["ok"] is False]
    unknown = [c for c in checks if c["ok"] is None]
    return {
        "phase": LivePhase.PREFLIGHT.value,
        "grant": {"issue": grant.grant_issue,
                  "comment_id": grant.grant_comment_id},
        "checks": checks,
        "blocking_failures": [c["name"] for c in blocking],
        "pending_remote_checks": [c["name"] for c in unknown],
        "preflight_pass": not blocking,
        "apply_phases": sorted(p.value for p in APPLY_PHASES),
        "completed_at_utc": now_iso(),
    }


def disk_free_bytes(path: pathlib.Path) -> int:
    try:
        return os.statvfs(str(path)).f_bavail * os.statvfs(str(path)).f_frsize
    except OSError:
        return 0


# --------------------------------------------------------------------------
# Read-only baseline export preparation (the fresh rollback snapshot)
# --------------------------------------------------------------------------


def prepare_readonly_export(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    runner: "LiveWranglerRunner | None" = None,
    execute: bool = False,
    at: dt.datetime | None = None,
) -> dict:
    """Plan (and, only when explicitly enabled, run) the read-only export.

    Refuses a duplicate full scratch/export copy: if the granted export already
    exists and hashes to the granted SHA-256, it is reused instead of exported
    again (no routine $20-equivalent copy). A live export requires the window
    open with the writer-freeze attestation.
    """
    assert_exact_target(grant)
    assert_baseline_binding(grant)
    out = pathlib.Path(grant.baseline.export_path).expanduser()
    free = disk_free_bytes(out.parent if out.parent.exists() else workspace)
    required = required_export_free_bytes(grant)
    if free < required:
        raise LiveAuthorizationError(
            f"insufficient disk for a fresh export: {free} bytes free < "
            f"{required} needed (32 GiB reserve + {grant.baseline.export_bytes} "
            f"baseline export + 10 GiB local restore)")
    if out.exists():
        existing = sha256_file(out)
        if existing == grant.baseline.export_sha256:
            return {
                "phase": LivePhase.EXPORT_BASELINE.value,
                "executed": False,
                "reused_existing_export": True,
                "export_path": str(out),
                "export_sha256": existing,
                "export_bytes": out.stat().st_size,
                "front_door": f"cf run {LIVE_READ_JOB}",
                "credential_scope": LIVE_READ_JOB,
                "remote_flag": True,
                "note": "granted fresh export already present and hash-verified; "
                        "no duplicate full copy is made",
                "completed_at_utc": now_iso(),
            }
        raise LiveAuthorizationError(
            f"refusing to overwrite an existing export whose hash "
            f"{existing} != granted {grant.baseline.export_sha256}")
    command = [
        "wrangler", "d1", "export", grant.target.db_name,
        "--output", str(out), "--remote", "-y",
    ]
    plan = {
        "phase": LivePhase.EXPORT_BASELINE.value,
        "executed": False,
        "read_only_export": True,
        "export_path": str(out),
        "command": command,
        "command_display": (
            f"cf run {LIVE_READ_JOB} -- wrangler d1 export "
            f"{grant.target.db_name} --output {out} --remote -y"),
        "front_door": f"cf run {LIVE_READ_JOB}",
        "credential_scope": LIVE_READ_JOB,
        "remote_flag": True,
        "granted_export_sha256": grant.baseline.export_sha256,
        "disk_free_bytes": free,
        "note": "read-only D1 export (--remote is load-bearing: without it "
                "wrangler exports the local dev DB, not the serving database); "
                "no write, no scratch copy",
    }
    if not execute:
        return {**plan, "completed_at_utc": now_iso()}
    assert_window_open(grant, at)
    if runner is None:
        raise LiveAuthorizationError(
            "executing the read-only export needs a live read-scoped runner")
    res = runner.run(["export", grant.target.db_name, "--output", str(out), "-y"],
                     timeout=7200)
    payload = {
        **plan,
        "executed": True,
        "exit_code": res.exit_code,
        "wall_seconds": round(res.wall_seconds, 2),
        "stderr_tail": res.stderr[-2000:],
    }
    if res.exit_code == 0 and out.exists():
        payload["export_sha256"] = sha256_file(out)
        payload["export_bytes"] = out.stat().st_size
        payload["matches_grant"] = payload["export_sha256"] == grant.baseline.export_sha256
    payload["completed_at_utc"] = now_iso()
    return payload


# --------------------------------------------------------------------------
# B1: Wrangler's own d1_migrations bookkeeping table (prepare before markers)
# --------------------------------------------------------------------------

MIGRATIONS_TABLE_INFO_SQL = f"PRAGMA table_info({D1_MIGRATIONS_TABLE})"
MIGRATIONS_TABLE_DDL_SQL = (
    "SELECT sql FROM sqlite_master WHERE type='table' AND name="
    f"'{D1_MIGRATIONS_TABLE}'")


def normalize_table_info(rows: Sequence[Mapping[str, Any]]) -> tuple:
    """`PRAGMA table_info` (the six-column read) as a stable column tuple."""
    ordered = sorted(rows, key=lambda r: int(r.get("cid") or 0))
    return tuple(
        (str(r.get("name")), str(r.get("type") or "").upper(),
         int(r.get("notnull") or 0), int(r.get("pk") or 0))
        for r in ordered
    )


def migrations_tracking_probe(runner: "LiveWranglerRunner") -> dict:
    """Read-only state of the bookkeeping table on the live target."""
    rows = runner_query(runner, MIGRATIONS_TABLE_INFO_SQL)
    if not rows:
        return {"present": False, "columns": [], "ddl": None}
    columns = [list(c) for c in normalize_table_info(rows)]
    ddl_rows = runner_query(runner, MIGRATIONS_TABLE_DDL_SQL)
    ddl = ddl_rows[0].get("sql") if ddl_rows else None
    return {"present": True, "columns": columns, "ddl": ddl}


def prepare_migrations_tracking(
    grant: LiveGrant,
    *,
    runner: "LiveWranglerRunner",
    execute: bool = False,
    at: dt.datetime | None = None,
) -> dict:
    """Ensure Wrangler's own `d1_migrations` exists before any marker slice.

    The committed migration's final bookkeeping slice inserts into
    `d1_migrations`; the live target does not have that table (review B1), so
    without this the forward would version the DB and then abort with
    `no such table`. The table is created only when absent, only with the
    exact statement Wrangler itself emits (recovered from the installed
    bundle when possible), and only inside an open single-writer window. A
    present table whose six-column `PRAGMA table_info` is not Wrangler's own is
    refused rather than silently accepted.

    Review B6: `--execute-prepare` (the standalone pre-export create) refuses
    before any IO — including the read-only survey probe below — unless the
    FULL apply authorization holds: exact target, approved SQL, a fresh
    hash-verified baseline export, the recomputed local-restore digest, an
    open single-writer window with no competing writer, the pinned Time-Travel
    bookmark and the grant-bound plan. `apply_forward` already holds exactly
    that proof when it calls this idempotently after every gate; without it,
    `--execute-prepare` cannot mutate the serving datastore before the rollback
    net exists. Without `--execute-prepare` the phase stays a read-only survey
    of the bookkeeping state.
    """
    assert_exact_target(grant)
    if execute:
        assert_apply_authorized(
            grant, workspace=pathlib.Path(runner.workspace), at=at,
            plan_kind="forward-split")
    probe = migrations_tracking_probe(runner)
    try:
        wrangler = wrangler_own_migrations_ddl()
    except LiveAuthorizationError:
        wrangler = {"ddl": D1_MIGRATIONS_DDL, "source": "adapter-constant",
                    "matches_constant": True}
    expected = tuple(D1_MIGRATIONS_COLUMNS)
    base = {
        "table": D1_MIGRATIONS_TABLE,
        "ddl": D1_MIGRATIONS_DDL,
        "ddl_source": wrangler["source"],
        "ddl_matches_wrangler_bundle": bool(wrangler.get("matches_constant", True)),
        "expected_columns": [list(c) for c in expected],
        "runs_before_markers": True,
        "before_marker_slice": "forward-slice-*-bookkeeping.sql",
    }
    if probe["present"]:
        columns = tuple(tuple(c) for c in probe["columns"])
        if columns != expected:
            raise LiveAuthorizationError(
                f"present {D1_MIGRATIONS_TABLE} columns {columns!r} are not "
                f"Wrangler's own {expected!r}; refusing to trust an arbitrary "
                "bookkeeping schema")
        if normalize_ddl(probe["ddl"]) != normalize_ddl(D1_MIGRATIONS_DDL):
            raise LiveAuthorizationError(
                f"present {D1_MIGRATIONS_TABLE} DDL differs from Wrangler's "
                f"own: {probe['ddl']!r}")
        payload = {**base, "present": True, "created": False,
                   "columns": probe["columns"]}
        rehearsal().append_phase_receipt(
            pathlib.Path(runner.workspace), "prepare-d1-migrations", payload)
        return payload

    plan = {**base, "present": False, "created": False, "executed": False,
            "would_create": True,
            "note": "bookkeeping table absent; will be created from "
                    "Wrangler's own DDL in an open window before the marker"}
    if not execute:
        return plan
    # The FULL apply authorization already ran before the survey probe above;
    # this is now only the window re-check and the idempotent create.
    assert_window_open(grant, at)
    res = runner.run(
        ["execute", grant.target.db_name, "-y", "--json", "--command",
         D1_MIGRATIONS_DDL])
    if res.exit_code != 0:
        raise LiveGateFailure(
            f"could not create {D1_MIGRATIONS_TABLE} "
            f"(exit {res.exit_code}): {res.stderr[-400:]}")
    after = migrations_tracking_probe(runner)
    columns = tuple(tuple(c) for c in after["columns"])
    if not after["present"] or columns != expected:
        raise LiveGateFailure(
            f"{D1_MIGRATIONS_TABLE} was created but its schema does not "
            f"match Wrangler's own: {after['columns']!r}")
    payload = {**base, "present": True, "created": True, "executed": True,
               "exit_code": res.exit_code, "columns": after["columns"]}
    rehearsal().append_phase_receipt(
        pathlib.Path(runner.workspace), "prepare-d1-migrations", payload)
    return payload


# --------------------------------------------------------------------------
# Read-only Time-Travel bookmark lookup (pinned capability, --remote)
# --------------------------------------------------------------------------


def _find_bookmark(obj: Any, depth: int = 0) -> str | None:
    if depth > 6:
        return None
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if "bookmark" in str(key).lower() and isinstance(value, str) and value:
                return value
        for value in obj.values():
            found = _find_bookmark(value, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_bookmark(value, depth + 1)
            if found:
                return found
    return None


def read_time_travel_bookmark(grant: LiveGrant, *,
                              runner: "LiveWranglerRunner") -> dict:
    """Read-only `wrangler d1 time-travel info <db> --json` (review minor).

    The bookmark cannot be captured through the pre-existing target parser
    (it parsed `info` as a D1 target); the parser fix plus this wrapper make
    the pinned bookmark a capability lookup through the read front door.
    """
    assert_exact_target(grant)
    # `d1 time-travel info` acts on the remote database and declares no
    # `--remote`; on Wrangler 4.147 passing it is a hard parse error
    # (`ERROR Unknown argument: remote`). The reviewed rehearsal learned this
    # for the remote-only verbs and `remote_d1_rehearsal._REMOTE_CAPABLE_VERBS`
    # omits `time-travel`; `remote=False` here pins the correct
    # `wrangler d1 time-travel info <db> --json` argv.
    res = runner.run(
        ["time-travel", "info", grant.target.db_name, "--json"], remote=False)
    if res.exit_code != 0:
        raise LiveGateFailure(
            f"time-travel info failed (exit {res.exit_code}): "
            f"{res.stderr[-400:]}")
    payload = ReadOnlyD1Client._parse_stdout(res)
    bookmark = _find_bookmark(payload)
    if not bookmark:
        raise LiveGateFailure(
            "time-travel info returned no bookmark; refusing to pin an "
            "empty rollback bookmark")
    return {
        "bookmark": bookmark,
        "command": ["wrangler", "d1", "time-travel", "info",
                    grant.target.db_name, "--json"],
        "command_display": (
            f"cf run {LIVE_READ_JOB} -- wrangler d1 time-travel info "
            f"{grant.target.db_name} --json"),
        "front_door": f"cf run {LIVE_READ_JOB}",
        "credential_scope": LIVE_READ_JOB,
        "target_db_uuid": grant.target.db_uuid,
        "captured_at_utc": now_iso(),
    }


# --------------------------------------------------------------------------
# B4: fresh local restore verification of the baseline export
# --------------------------------------------------------------------------


def local_restore_dir(workspace: pathlib.Path,
                      override: str | pathlib.Path | None = None) -> pathlib.Path:
    """The adjacent artifact directory a restore is written into (never the repo)."""
    base = (pathlib.Path(override).expanduser() if override
            else pathlib.Path(workspace) / "snapshots")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _local_rows(sqlite_path: pathlib.Path, sql: str) -> list[dict]:
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    try:
        cur = con.execute(sql)
        columns = [d[0] for d in cur.description] if cur.description else []
        return [dict(zip(columns, row)) for row in cur.fetchall()]
    finally:
        con.close()


def _local_scalar(sqlite_path: pathlib.Path, sql: str) -> Any:
    rows = _local_rows(sqlite_path, sql)
    if not rows:
        return None
    return next(iter(rows[0].values()))


def _import_export_into_sqlite(export_path: pathlib.Path,
                               sqlite_path: pathlib.Path) -> dict:
    """Import a D1 SQL export into a fresh local SQLite (review B4).

    Uses the reviewed CLI importer when the `sqlite3` binary is available, and
    a pure-Python `executescript` fallback otherwise (so the gate is not
    silently skipped in a bare environment).
    """
    rh = rehearsal()
    if sqlite_path.exists():
        sqlite_path.unlink()
    if shutil.which("sqlite3"):
        report = rh.import_sql_into_sqlite(export_path, sqlite_path)
        if report.get("exit") == 0:
            return report
    script = export_path.read_text(encoding="utf-8", errors="replace")
    conn = sqlite3.connect(str(sqlite_path))
    try:
        conn.executescript(script)
        conn.commit()
    except sqlite3.Error as exc:
        return {"sqlite_path": str(sqlite_path), "exit": 1,
                "stderr_tail": f"{exc}"[:2000]}
    finally:
        conn.close()
    return {"sqlite_path": str(sqlite_path), "exit": 0, "stderr_tail": ""}


def export_table_names(export_path: pathlib.Path) -> list[str]:
    """Tables declared by the export SQL (the full-source cell set)."""
    text = export_path.read_text(encoding="utf-8", errors="replace")
    names = re.findall(
        r'CREATE TABLE (?:IF NOT EXISTS )?"?([A-Za-z0-9_]+)"?\s*[("]', text,
        re.IGNORECASE)
    return sorted(set(names))


def restore_content_digest(
    restore_path: pathlib.Path,
    *,
    export_sha256: str,
    target_db_uuid: str,
    export_tables: Sequence[str],
    expected_counts: Mapping[str, int],
    expected_warnings: Mapping[str, Any],
) -> dict:
    """The ACTUAL content digest of a restored SQLite, never a self-assertion.

    Re-reads the artifact every time it is computed, so `assert_apply_authorized`
    cannot accept a hand-written receipt.
    """
    counts = {
        table: (_local_scalar(
            restore_path, f'SELECT COUNT(*) AS n FROM "{table}"')
            if _local_scalar(restore_path,
                             "SELECT COUNT(*) FROM sqlite_master WHERE "
                             f"type='table' AND name='{table}'") else None)
        for table in sorted(expected_counts)
    }
    counts = {k: (int(v) if v is not None else None) for k, v in counts.items()}
    live_warnings = warning_distributions(
        lambda sql: _local_rows(restore_path, sql))
    warnings = {label: live_warnings.get(label)
                for label in sorted(expected_warnings)}
    schema_version = _local_scalar(
        restore_path,
        "SELECT schema_value FROM site_schema_info WHERE schema_key="
        "'public_d1_schema_version'") if _local_scalar(
            restore_path, "SELECT COUNT(*) FROM sqlite_master WHERE "
            "type='table' AND name='site_schema_info'") else None
    restored_tables = sorted(
        r["name"] for r in _local_rows(
            restore_path,
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"))
    integrity = _local_scalar(restore_path, "PRAGMA integrity_check")
    fk = _local_rows(restore_path, "PRAGMA foreign_key_check")
    payload = {
        "export_sha256": export_sha256,
        "target_db_uuid": target_db_uuid,
        "schema_version": schema_version,
        "table_counts": counts,
        "warning_distributions": warnings,
        "export_tables": sorted(export_tables),
        "restored_tables": restored_tables,
        "integrity_check": integrity,
        "foreign_key_check": fk,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return {**payload,
            "restore_content_sha256": hashlib.sha256(blob.encode()).hexdigest()}


def local_verify_restore(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    restore_dir_path: str | pathlib.Path | None = None,
) -> dict:
    """Fresh LOCAL restore of the pinned export, verified before apply (B4).

    Imports the exact pinned export into an adjacent artifact SQLite, then
    checks `integrity_check`, `foreign_key_check`, schema marker, the pinned
    per-table counts, the pinned warning distributions and the full-source
    export table set. The receipt carries the ACTUAL content digest; a failure
    is refused, never recorded as a pass.
    """
    assert_exact_target(grant)
    workspace = pathlib.Path(workspace)
    export_path = pathlib.Path(grant.baseline.export_path).expanduser()
    if not export_path.exists():
        raise LiveGateFailure(
            f"baseline export {export_path} is not present; run the read-only "
            "export phase before local-verify")
    export_sha = sha256_file(export_path)
    if not grant.baseline.export_sha256 or export_sha != grant.baseline.export_sha256:
        raise LiveGateFailure(
            f"baseline export sha256 {export_sha} != granted "
            f"{grant.baseline.export_sha256!r}; refusing to verify a different "
            "export")
    restore_path = local_restore_dir(workspace, restore_dir_path) / (
        f"{export_path.stem}.restore.sqlite")
    imp = _import_export_into_sqlite(export_path, restore_path)
    export_tables = export_table_names(export_path)
    digest = restore_content_digest(
        restore_path,
        export_sha256=export_sha,
        target_db_uuid=grant.target.db_uuid,
        export_tables=export_tables,
        expected_counts=grant.baseline.table_counts,
        expected_warnings=grant.baseline.warning_distributions,
    )
    counts_ok = all(
        digest["table_counts"].get(t) == int(grant.baseline.table_counts[t])
        for t in grant.baseline.table_counts)
    warnings_ok = all(
        digest["warning_distributions"].get(k) == v
        for k, v in grant.baseline.warning_distributions.items())
    tables_ok = bool(export_tables) and set(export_tables) <= set(
        digest["restored_tables"])
    totals = sum(int(v) for v in grant.baseline.table_counts.values())
    restored_total = sum(
        int(v) for v in digest["table_counts"].values() if v is not None)
    schema_ok = digest["schema_version"] == grant.baseline.schema_version
    passed = bool(
        imp.get("exit") == 0
        and digest["integrity_check"] == "ok"
        and not digest["foreign_key_check"]
        and schema_ok and counts_ok and warnings_ok and tables_ok
        and (not grant.baseline.table_counts or restored_total == totals)
    )
    payload = {
        "phase": LivePhase.LOCAL_VERIFY.value,
        "read_only": True,
        "remote_io": False,
        "export_path": str(export_path),
        "export_sha256": export_sha,
        "export_bytes": export_path.stat().st_size,
        "target_db_uuid": grant.target.db_uuid,
        "restore_path": str(restore_path),
        "restore_import": imp,
        "export_tables": export_tables,
        "restored_tables": digest["restored_tables"],
        "schema_version": digest["schema_version"],
        "expected_schema_version": grant.baseline.schema_version,
        "schema_version_matches": schema_ok,
        "integrity_check": digest["integrity_check"],
        "foreign_key_check": digest["foreign_key_check"],
        "table_counts": digest["table_counts"],
        "expected_table_counts": dict(grant.baseline.table_counts),
        "counts_match_baseline": counts_ok,
        "warning_distributions": digest["warning_distributions"],
        "expected_warning_distributions": dict(grant.baseline.warning_distributions),
        "warnings_match_baseline": warnings_ok,
        "full_source_tables_present": tables_ok,
        "restored_total_rows": restored_total,
        "expected_total_rows": totals,
        "restore_content_sha256": digest["restore_content_sha256"],
        "passed": passed,
        "completed_at_utc": now_iso(),
    }
    rehearsal().append_phase_receipt(
        workspace, "local-restore-verify",
        {k: v for k, v in payload.items() if k != "restore_import"})
    if not passed:
        raise LiveGateFailure(
            "local restore verification failed: "
            f"integrity={digest['integrity_check']!r} "
            f"fk={len(digest['foreign_key_check'])} "
            f"schema_ok={schema_ok} counts_ok={counts_ok} "
            f"warnings_ok={warnings_ok} tables_present={tables_ok}")
    return payload


def _latest_phase_receipt(workspace: pathlib.Path, phase: str) -> pathlib.Path | None:
    candidates = list((pathlib.Path(workspace) / "receipts").glob(
        f"{phase}-receipt*.json"))
    if not candidates:
        return None

    def version(p: pathlib.Path) -> int:
        m = re.search(r"-receipt(?:-(\d+))?\.json$", p.name)
        return int(m.group(1)) if m and m.group(1) else 1

    return max(candidates, key=version)


def assert_restore_verified(grant: LiveGrant,
                            workspace: pathlib.Path) -> dict:
    """Apply requires the fresh local restore to be proven and unchanged.

    The receipt must be bound to the same export and target, and the digest is
    recomputed from the actual restored artifact here — so a receipt cannot
    self-assert its way past apply, and a later edit to the restore is caught.
    """
    path = _latest_phase_receipt(workspace, "local-restore-verify")
    if path is None:
        raise LiveApplyHeldError(
            "apply is held: no local restore verification receipt for the fresh "
            "export; run --phase local-verify first")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("export_sha256") != grant.baseline.export_sha256:
        raise LiveAuthorizationError(
            "local restore receipt is bound to a different export sha256")
    if data.get("target_db_uuid") != grant.target.db_uuid:
        raise LiveTargetMismatchError(
            "local restore receipt is bound to a different target database")
    if not data.get("passed"):
        raise LiveAuthorizationError(
            "local restore verification receipt is not a pass")
    if data.get("integrity_check") != "ok":
        raise LiveAuthorizationError(
            "local restore integrity_check is not ok")
    if data.get("foreign_key_check"):
        raise LiveAuthorizationError(
            "local restore foreign_key_check is not empty")
    expected_counts = {k: int(v) for k, v in grant.baseline.table_counts.items()}
    recorded = {k: v for k, v in (data.get("table_counts") or {}).items()}
    if recorded != expected_counts:
        raise LiveAuthorizationError(
            "local restore counts do not match the grant baseline")
    restore_path = pathlib.Path(data.get("restore_path") or "")
    if not restore_path.exists():
        raise LiveApplyHeldError(
            f"apply is held: the adjacent restore SQLite {restore_path} is "
            "gone; re-run --phase local-verify")
    recomputed = restore_content_digest(
        restore_path,
        export_sha256=data["export_sha256"],
        target_db_uuid=data["target_db_uuid"],
        export_tables=data.get("export_tables") or [],
        expected_counts=grant.baseline.table_counts,
        expected_warnings=grant.baseline.warning_distributions,
    )
    if recomputed["restore_content_sha256"] != data.get("restore_content_sha256"):
        raise LiveAuthorizationError(
            "the adjacent restore SQLite changed since verification; refusing "
            "to treat a stale restore as accounted")
    return {
        "restore_receipt": str(path),
        "restore_path": str(restore_path),
        "export_sha256": data["export_sha256"],
        "restore_content_sha256": recomputed["restore_content_sha256"],
        "integrity_check": data["integrity_check"],
        "foreign_key_check": data["foreign_key_check"],
        "table_counts_match": True,
        "warnings_match": all(
            recomputed["warning_distributions"].get(k) == v
            for k, v in grant.baseline.warning_distributions.items()),
    }


def collect_readonly_reverse_bounds(
    query_fn: Callable[[str], list[dict]], revert_path: pathlib.Path
) -> dict[str, tuple[int, int, int]]:
    """Read-only MIN/MAX/COUNT bounds for every reverse backfill target.

    The table whitelist is parsed from the revert file (the
    `migration_20260827_preimage_<table>_rowkey` groups); the SELECT shape is
    fixed MIN(rowid)/MAX(rowid)/COUNT(*) and nothing else is issued.
    """
    text = pathlib.Path(revert_path).read_text(encoding="utf-8")
    tables = sorted(set(re.findall(
        r'(?i)CREATE\s+INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?'
        r'migration_20260827_preimage_(\w+)_rowkey', text)))
    bounds: dict[str, tuple[int, int, int]] = {}
    for table in tables:
        rows = query_fn(
            f'SELECT MIN(rowid) lo, MAX(rowid) hi, COUNT(*) c FROM "{table}"')
        if rows and rows[0].get("lo") is not None and int(rows[0].get("c") or 0):
            bounds[table] = (int(rows[0]["lo"]), int(rows[0]["hi"]),
                              int(rows[0]["c"]))
    return bounds


# --------------------------------------------------------------------------
# Read-only forward verification (gates only; held write is never reached)
# --------------------------------------------------------------------------


def verify_forward_readonly(
    *,
    count_fn: Callable[[str], int],
    expected_counts: Mapping[str, int],
) -> dict:
    """Run only the read-only count gate over the plan.

    `count_fn` is injectable and must be read-only. Any mismatch fails the run;
    no slice is applied, and this function constructs no writable runner.
    """
    failures: list[dict] = []
    entries: list[dict] = []
    for table in sorted(expected_counts):
        try:
            live = count_fn(table)
        except Exception as exc:  # noqa: BLE001 - receipted per table
            failures.append({"table": table, "error": str(exc)[:400]})
            continue
        matches = live == expected_counts[table]
        entries.append({"table": table, "live": live,
                        "expected": expected_counts[table], "matches": matches})
        if not matches:
            failures.append({"table": table, "live": live,
                             "expected": expected_counts[table]})
    return {
        "phase": LivePhase.VERIFY_FORWARD.value,
        "read_only": True,
        "applied_slices": 0,
        "tables_checked": len(expected_counts),
        "entries": entries,
        "failures": failures,
        "passed": not failures,
        "completed_at_utc": now_iso(),
    }


# --------------------------------------------------------------------------
# Live apply (forward / reverse) through the reviewed execution core
# --------------------------------------------------------------------------


MAX_COUNT_ONLY_SKIPS = 43
"""Measured bound on count-only resume skips (the rehearsal receipt records
43 resumed skips whose source table had already been dropped, proven only by a
live destination count matching a receipted historical count). A plan that
would need more than this many count-only skips is not the reviewed packaging
and is refused rather than resumed blind."""


@dataclass(frozen=True)
class LiveBinding:
    """Receipt-shaped binding for the reviewed plan/gate/resume helpers.

    This is NOT a forged scratch ``CreationReceipt``: it carries only the
    grant's exact target. The scratch central allowlist never sees it because
    the live path injects the adapter's typed guard instead. The reviewed
    helpers read ``.db_name`` / ``.db_uuid`` from it and nothing else.
    """

    db_name: str
    db_uuid: str
    account_id: str
    reverse_file: str
    config_path: str
    migrations_dir: str
    scope: str = "live-exact-target-grant-only"


def _live_binding(grant: LiveGrant, runner: "LiveWranglerRunner") -> LiveBinding:
    return LiveBinding(
        db_name=grant.target.db_name,
        db_uuid=grant.target.db_uuid,
        account_id=grant.target.account_id,
        reverse_file=str(REPO_ROOT / REVERT_REL),
        config_path=str(runner.config_path),
        migrations_dir=str((REPO_ROOT / MIGRATION_REL).parent),
    )


def assert_apply_authorized(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    repo_root: pathlib.Path | None = None,
    at: dt.datetime | None = None,
    plan_kind: str = "forward-split",
) -> dict:
    """The full typed authorization an apply needs. Refuses before any IO.

    Preparation-state refusals (no open window, no freeze attestation, no
    fresh export, no bookmark, no bound plan) raise ``LiveApplyHeldError``; a
    mismatch in a supplied proof is a hard ``LiveAuthorizationError``.
    """
    root = pathlib.Path(repo_root or REPO_ROOT)
    workspace = pathlib.Path(workspace)
    assert_exact_target(grant)
    assert_baseline_binding(grant)
    approved = assert_approved_sql(grant, root)

    window = grant.maintenance_window
    if window.competing_writer:
        raise LiveApplyHeldError(
            "apply is held: a competing writer is recorded "
            f"({window.competing_writer!r}); the window needs a single-writer "
            "freeze")
    if not window.writer_freeze_attested:
        raise LiveApplyHeldError(
            "apply is held: the grant does not attest the single-writer freeze")
    if not window.is_open(at):
        raise LiveApplyHeldError(
            "apply is held: the maintenance window is not open "
            f"({window.start_utc} .. {window.end_utc})")

    export_path = pathlib.Path(grant.baseline.export_path).expanduser()
    if not export_path.exists():
        raise LiveApplyHeldError(
            f"apply is held: the fresh baseline export {export_path} is not "
            "present; export it inside the window and re-pin the grant")
    export_sha = sha256_file(export_path)
    if export_sha != grant.baseline.export_sha256:
        raise LiveAuthorizationError(
            f"baseline export sha256 {export_sha} != granted "
            f"{grant.baseline.export_sha256}")
    if not grant.rollback.bookmark:
        raise LiveApplyHeldError(
            "apply is held: no Time-Travel bookmark is pinned in the grant")
    if grant.rollback.restore_sha256 != grant.baseline.export_sha256:
        raise LiveAuthorizationError(
            "rollback restore sha256 does not match the fresh baseline export")
    restore_proof = assert_restore_verified(grant, workspace)

    granted_digest = (grant.plan.forward_plan_sha256
                      if plan_kind == "forward-split"
                      else grant.plan.reverse_plan_sha256)
    try:
        digest = plan_content_sha256(workspace, plan_kind)
    except LivePlanDriftError as exc:
        raise LivePlanDriftError(
            f"apply is held: no {plan_kind} plan built yet ({exc})") from exc
    if not granted_digest or digest != granted_digest:
        raise LivePlanDriftError(
            f"{plan_kind} content address {digest} != granted "
            f"{granted_digest!r}; re-pin the plan from the read-only bounds "
            "before apply")
    return {
        "exact_target": grant.target.db_uuid,
        "approved_sql": approved,
        "baseline_export_sha256": export_sha,
        "baseline_export_bytes": export_path.stat().st_size,
        "restore_proof": restore_proof,
        "window": [window.start_utc, window.end_utc],
        "writer_freeze_attested": window.writer_freeze_attested,
        "competing_writer": window.competing_writer,
        "bookmark": grant.rollback.bookmark,
        "plan_kind": plan_kind,
        "plan_content_sha256": digest,
    }


def verify_worker_release_unchanged(
    grant: LiveGrant, *, identity_payloads: Mapping[str, Any] | None,
) -> dict:
    """Read-only product-native proof that the serving release is unchanged.

    Runs after the forward marker (all gates passed). Fails closed: without
    injected read payloads it refuses rather than claiming a check.
    """
    if identity_payloads is None:
        raise LiveGateFailure(
            "apply requires an injected product-native identity read to verify "
            "the Worker release is unchanged after the marker; none was given")
    report = product_native_identity(
        grant,
        script_name=identity_payloads.get("script_name", ""),
        settings_json=identity_payloads.get("settings_json"),
        deployments_json=identity_payloads.get("deployments_json"),
        version_bindings=identity_payloads.get("version_bindings") or [],
        health_json=identity_payloads.get("health_json"),
    )
    if not report["all_ok"]:
        raise LiveGateFailure(
            "post-apply Worker release verification failed: the serving "
            f"release/deployment changed ({report['checks']})")
    return {
        "worker_release_unchanged": True,
        "release_id": grant.release_id,
        "identity_ok": report["identity_ok"],
        "exact_target_checks": report["exact_target_checks"],
    }


def _forward_gate_report(name: str, ctx, migration: pathlib.Path) -> dict:
    rh = rehearsal()
    if name == "copy-validation":
        return rh.forward_copy_gate(ctx, migration_path=migration)
    if name == "final-validation":
        return rh.forward_final_gate(ctx, migration_path=migration)
    raise LiveGateFailure(f"unknown forward gate {name!r}")


def _reverse_gate_report(name: str, ctx, revert: pathlib.Path) -> dict:
    rh = rehearsal()
    if name == "validate-backfill":
        return rh.reverse_backfill_gate(ctx, revert_path=revert)
    raise LiveGateFailure(f"unknown reverse gate {name!r}")


def _execute_query_slice(
    sl: Mapping[str, Any], ctx, runner: "LiveWranglerRunner",
    binding: LiveBinding,
) -> tuple[Any, dict]:
    """One query-endpoint slice with the reviewed transient-drop resilience."""
    rh = rehearsal()
    kind = sl["kind"]
    target = (rh.require_drop_slice_target(
        kind, sl["statements"], label=f"query-endpoint {sl.get('file', kind)}")
        if kind in rh.DROP_KIND_OBJECT_TYPES else None)
    sql = sl["statements"][0]
    res = rh.run_wrangler_d1(
        ["execute", binding.db_name, "-y", "--json", "--command", sql],
        runner.env, ctx.cwd, runner.config_path, binding, runner.executor,
        timeout=1800, guard=runner.guard)
    extra: dict = {}
    if target is not None and res.exit_code != 0:
        if not rh.remote_object_exists(rh.DROP_KIND_OBJECT_TYPES[kind], target, ctx):
            extra["drop_polling_note"] = (
                f"exit {res.exit_code} but target verified absent afterwards")
            res = rh.RunResult(argv=res.argv, exit_code=0, stdout=res.stdout,
                               stderr=res.stderr, wall_seconds=res.wall_seconds)
    return res, extra


def _record_count_only_skip(
    count_only_skips: list[dict], *, slice_name: str, proof: Mapping[str, Any],
    cap: int = MAX_COUNT_ONLY_SKIPS,
) -> str | None:
    """Record a count-only resume skip and enforce the reviewed cap.

    Returns a refusal string when the cap is exceeded, else None. The record
    keeps the skip reason and the historical receipts the live count was
    verified against, so the checkpoint is explicit rather than positional.
    """
    count_only_skips.append({
        "slice": slice_name,
        "reason": "source already dropped; live destination count matches a "
                  "receipted historical count",
        "verified_against": proof.get("verified_against"),
    })
    if len(count_only_skips) > cap:
        return f"count-only skip cap {cap} exceeded at {slice_name}"
    return None


def _run_reviewed_slices(
    *,
    slices: Sequence[Mapping[str, Any]],
    out_dir: pathlib.Path,
    ctx,
    binding: LiveBinding,
    runner: "LiveWranglerRunner",
    workspace: pathlib.Path,
    repo_root: pathlib.Path,
    phase_name: str,
    base: str,
    migration_path: pathlib.Path,
    revert_path: pathlib.Path,
    reverse: bool,
    resume_from_slice: int,
) -> dict:
    """The reviewed split loop, reusing the reviewed gates/plan/resume.

    Identical ordering discipline to the rehearsal: content-addressed plan,
    positional skip only with live per-slice proof, copy/final gates before
    the marker, backfill gate before every preimage drop, and truthful
    per-slice outcome counts. Count-only skips are capped.

    Gate receipts use the reviewed names (`forward-gate-<gate>` /
    `reverse-gate-<gate>`) so the reviewed resume helpers
    (`passing_gate_receipt`, `prior_pair_counts`) find exactly the proof a
    live resume needs.
    """
    rh = rehearsal()
    per_slice: list[dict] = []
    count_only_skips: list[dict] = []
    aborted: str | None = None
    first_exec_pos = rh.first_exec_position(slices, resume_from_slice)
    gate_prefix = f"{base}-gate-"
    t0 = dt.datetime.now(dt.timezone.utc)
    for idx, sl in enumerate(slices, start=1):
        positional_before = (
            idx < first_exec_pos
            or (sl.get("kind") != "gate"
                and rh.split_slice_file_num(sl) < resume_from_slice))
        if positional_before and sl.get("kind") == "gate":
            pass_rec = rh.passing_gate_receipt(
                workspace, gate_prefix + sl["gate"], receipt=binding)
            if pass_rec is not None:
                per_slice.append({
                    "slice": f"gate:{sl['gate']}", "kind": "gate",
                    "skipped_already_applied": True,
                    "skip_proof": {"kind": "gate",
                                   "passing_receipt": pass_rec},
                    "sha256": sl.get("sha256")})
                continue
            # no passing receipt: fall through and RE-RUN the gate
        elif positional_before:
            proof = rh.verify_positional_skip(sl, ctx)
            entry = {"slice": sl.get("file", f"gate:{sl.get('gate')}"),
                     "kind": sl["kind"], "skipped_already_applied": True,
                     "skip_proof": proof, "sha256": sl.get("sha256")}
            per_slice.append(entry)
            if proof.get("source_already_dropped"):
                refusal = _record_count_only_skip(
                    count_only_skips, slice_name=entry["slice"], proof=proof)
                if refusal is not None:
                    aborted = refusal
                    break
            continue
        if sl.get("kind") == "gate":
            name = sl["gate"]
            try:
                report = (_reverse_gate_report(name, ctx, revert_path)
                          if reverse else
                          _forward_gate_report(name, ctx, migration_path))
            except rh.GateFailure as exc:
                rh.append_phase_receipt(
                    workspace, f"{base}-gate-{name}", {
                        "phase": phase_name, "gate": name, "failed": True,
                        "error": str(exc)[:4000],
                        "repro_binding": rh.repro_binding(repo_root, binding)})
                per_slice.append({"slice": f"gate:{name}", "kind": "gate",
                                  "failed": True, "error": str(exc)[:2000]})
                aborted = f"gate:{name}"
                break
            rh.append_phase_receipt(
                workspace, f"{base}-gate-{name}", {
                    "phase": phase_name, "gate": name, "failed": False,
                    "report": report,
                    "repro_binding": rh.repro_binding(repo_root, binding)})
            per_slice.append({"slice": f"gate:{name}", "kind": "gate",
                              "passed": True})
            continue
        sl_path = (out_dir / sl["file"]) if sl.get("file") else None
        try:
            if sl.get("endpoint") == "query":
                res, extra = _execute_query_slice(sl, ctx, runner, binding)
            elif sl["kind"] in ("drop", "drop_index"):
                res, extra = rh.execute_drop_resilient(
                    sl_path, sl["kind"], env=runner.env, worker_dir=ctx.cwd,
                    config_path=runner.config_path, receipt=binding,
                    runner=runner.executor, ctx=ctx)
            else:
                res = rh.run_wrangler_d1(
                    ["execute", binding.db_name, "--file", str(sl_path), "-y"],
                    runner.env, ctx.cwd, runner.config_path, binding,
                    runner.executor, timeout=1800, guard=runner.guard)
                extra = {}
        except rh.GateFailure as exc:
            per_slice.append({"slice": sl.get("file"), "kind": sl["kind"],
                              "failed": True, "error": str(exc)[:2000]})
            aborted = str(sl.get("file"))
            break
        entry = {
            "slice": sl.get("file"), "kind": sl["kind"],
            "statements": len(sl["statements"]),
            "window": sl.get("window"),
            "exit_code": res.exit_code,
            "wall_seconds": round(res.wall_seconds, 2),
            "stderr_tail": rh.scrub(res.stderr[-1200:]) if res.exit_code else None,
            **extra,
        }
        per_slice.append(entry)
        if res.exit_code != 0:
            aborted = sl.get("file")
            break
    wall = (dt.datetime.now(dt.timezone.utc) - t0).total_seconds()
    outcome_counts, failed = rh.split_outcome_counts(per_slice)
    return {
        "per_slice": per_slice,
        "failed": failed,
        "aborted_at": aborted,
        "slices_attempted": outcome_counts["slices_attempted"],
        "slices_applied": outcome_counts["slices_applied"],
        "slices_failed": outcome_counts["slices_failed"],
        "wall_seconds": round(wall, 1),
        "count_only_skips": count_only_skips,
        "gate_prefix": gate_prefix,
    }


def apply_forward(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    runner: "LiveWranglerRunner",
    repo_root: pathlib.Path | None = None,
    bounds: Mapping[str, tuple[int, int]] | None = None,
    query_fn: Callable[[str], list[dict]] | None = None,
    window_rows: int | None = None,
    resume_from_slice: int = 1,
    at: dt.datetime | None = None,
    identity_payloads: Mapping[str, Any] | None = None,
) -> dict:
    """Apply the reviewed forward split through the reviewed core.

    Executable only when ``assert_apply_authorized`` passes (exact target,
    approved SQL, fresh verified export + restore hash, open single-writer
    window, bookmark, grant-bound plan). The marker slice runs only after the
    final-validation gate; afterwards the Worker release is verified unchanged.
    """
    root = pathlib.Path(repo_root or REPO_ROOT)
    workspace = pathlib.Path(workspace)
    rh = rehearsal()
    migration = root / MIGRATION_REL
    migration_sha = sha256_file(migration)
    if migration_sha != grant.approved_sql.migration_sha256:
        raise LiveAuthorizationError(
            "forward migration is not the granted migration sha")
    window_rows = window_rows or grant.plan.window_rows
    if resume_from_slice > 1:
        plan = rh.load_plan_for_resume(
            "forward-split", workspace=workspace, source_sha256=migration_sha,
            harness_sha256=sha256_file(REHEARSAL_PATH),
            receipt=_live_binding(grant, runner), window_rows=window_rows,
            rebind_harness=False)
        slices = plan["slices"]
    else:
        plan = build_forward_plan(
            grant, workspace, bounds=bounds, window_rows=window_rows,
            query_fn=query_fn, source_sha256=migration_sha)
        slices = plan["slices"]
    order = assert_plan_gate_order(plan)
    authz = assert_apply_authorized(
        grant, workspace=workspace, repo_root=root, at=at,
        plan_kind="forward-split")
    # B1: Wrangler's own bookkeeping table must exist before the marker slice
    # (the committed plan's only bookkeeping slice inserts into it). Creating
    # it here, inside the same guarded runner and after authorization, is
    # idempotent and never touches application data.
    tracking = prepare_migrations_tracking(
        grant, runner=runner, execute=True, at=at)
    binding = _live_binding(grant, runner)
    ctx = rh.GateContext(
        receipt=binding, env=runner.env, cwd=runner.cwd,
        config_path=runner.config_path, runner=runner.executor,
        window_rows=window_rows, workspace=workspace, guard=runner.guard)
    run = _run_reviewed_slices(
        slices=slices, out_dir=workspace / "scratch" / "forward-slices",
        ctx=ctx, binding=binding, runner=runner, workspace=workspace,
        repo_root=root, phase_name="live-apply-forward", base="forward",
        migration_path=migration, revert_path=root / REVERT_REL,
        reverse=False, resume_from_slice=resume_from_slice)
    release_proof = None
    if run["aborted_at"] is None:
        release_proof = verify_worker_release_unchanged(
            grant, identity_payloads=identity_payloads)
    payload = {
        "phase": LivePhase.APPLY_FORWARD.value,
        "applied": run["aborted_at"] is None,
        "authorization": authz,
        "d1_migrations_tracking": tracking,
        "gate_order": order,
        "plan": {"path": str(_force_plan_path(workspace, "forward-split")),
                 "content_sha256": plan_content_sha256(
                     workspace, "forward-split"),
                 "mode": "resume" if resume_from_slice > 1 else "fresh"},
        "slices_total": len(slices),
        "slices_attempted": run["slices_attempted"],
        "slices_applied": run["slices_applied"],
        "slices_failed": run["slices_failed"],
        "aborted_at": run["aborted_at"],
        "count_only_skips": run["count_only_skips"],
        "count_only_skip_cap": MAX_COUNT_ONLY_SKIPS,
        "worker_release": release_proof,
        "slices": run["per_slice"],
        "completed_at_utc": now_iso(),
    }
    rh.append_phase_receipt(workspace, "live-apply-forward", {
        k: v for k, v in payload.items() if k != "slices"})
    # The reviewed split receipt name is written too: the reviewed resume
    # helpers (`prior_pair_counts`) read `forward-split-receipt*`.
    rh.append_phase_receipt(workspace, "forward-split", {
        "phase": "live-apply-forward",
        "mode": payload["plan"]["mode"],
        "repro_binding": rh.repro_binding(root, binding),
        "slices_total": payload["slices_total"],
        "slices_attempted": payload["slices_attempted"],
        "slices_applied": payload["slices_applied"],
        "slices_failed": payload["slices_failed"],
        "aborted_at": payload["aborted_at"],
        "slices": payload["slices"],
    })
    return payload


def apply_reverse(
    grant: LiveGrant,
    *,
    workspace: pathlib.Path,
    runner: "LiveWranglerRunner",
    repo_root: pathlib.Path | None = None,
    bounds: Mapping[str, tuple[int, int, int]] | None = None,
    window_rows: int | None = None,
    resume_from_slice: int = 1,
    at: dt.datetime | None = None,
    identity_payloads: Mapping[str, Any] | None = None,
) -> dict:
    """Apply the reviewed reverse (rollback) split through the reviewed core.

    The reviewed backfill gate runs before any preimage table is dropped, so
    the original legacy values/indexes are re-verified in their columns first;
    the Worker release is verified unchanged after the run.
    """
    root = pathlib.Path(repo_root or REPO_ROOT)
    workspace = pathlib.Path(workspace)
    rh = rehearsal()
    revert = root / REVERT_REL
    revert_sha = sha256_file(revert)
    if revert_sha != grant.approved_sql.revert_sha256:
        raise LiveAuthorizationError(
            "reverse file is not the granted revert sha")
    window_rows = window_rows or grant.plan.window_rows
    if resume_from_slice > 1:
        plan = rh.load_plan_for_resume(
            "reverse-split", workspace=workspace, source_sha256=revert_sha,
            harness_sha256=sha256_file(REHEARSAL_PATH),
            receipt=_live_binding(grant, runner), window_rows=window_rows,
            rebind_harness=False)
        slices = plan["slices"]
    else:
        plan = build_reverse_plan(
            grant, workspace, bounds=bounds, window_rows=window_rows,
            source_sha256=revert_sha)
        slices = plan["slices"]
    order = assert_reverse_plan_gate_order(plan)
    authz = assert_apply_authorized(
        grant, workspace=workspace, repo_root=root, at=at,
        plan_kind="reverse-split")
    binding = _live_binding(grant, runner)
    ctx = rh.GateContext(
        receipt=binding, env=runner.env, cwd=runner.cwd,
        config_path=runner.config_path, runner=runner.executor,
        window_rows=window_rows, workspace=workspace, guard=runner.guard)
    run = _run_reviewed_slices(
        slices=slices, out_dir=workspace / "scratch" / "reverse-slices",
        ctx=ctx, binding=binding, runner=runner, workspace=workspace,
        repo_root=root, phase_name="live-apply-reverse", base="reverse",
        migration_path=root / MIGRATION_REL, revert_path=revert,
        reverse=True, resume_from_slice=resume_from_slice)
    release_proof = None
    if run["aborted_at"] is None:
        release_proof = verify_worker_release_unchanged(
            grant, identity_payloads=identity_payloads)
    payload = {
        "phase": LivePhase.APPLY_REVERSE.value,
        "applied": run["aborted_at"] is None,
        "authorization": authz,
        "gate_order": order,
        "plan": {"path": str(_force_plan_path(workspace, "reverse-split")),
                 "content_sha256": plan_content_sha256(
                     workspace, "reverse-split"),
                 "mode": "resume" if resume_from_slice > 1 else "fresh"},
        "slices_total": len(slices),
        "slices_attempted": run["slices_attempted"],
        "slices_applied": run["slices_applied"],
        "slices_failed": run["slices_failed"],
        "aborted_at": run["aborted_at"],
        "count_only_skips": run["count_only_skips"],
        "count_only_skip_cap": MAX_COUNT_ONLY_SKIPS,
        "worker_release": release_proof,
        "slices": run["per_slice"],
        "completed_at_utc": now_iso(),
    }
    rh.append_phase_receipt(workspace, "live-apply-reverse", {
        k: v for k, v in payload.items() if k != "slices"})
    rh.append_phase_receipt(workspace, "reverse-split", {
        "phase": "live-apply-reverse",
        "mode": payload["plan"]["mode"],
        "repro_binding": rh.repro_binding(root, binding),
        "slices_total": payload["slices_total"],
        "slices_attempted": payload["slices_attempted"],
        "slices_applied": payload["slices_applied"],
        "slices_failed": payload["slices_failed"],
        "aborted_at": payload["aborted_at"],
        "slices": payload["slices"],
    })
    return payload


# --------------------------------------------------------------------------
# Phase dispatch
# --------------------------------------------------------------------------


def _count_fn_from_client(client: ReadOnlyD1Client) -> Callable[[str], int]:
    def count(table: str) -> int:
        res = client.query(f'SELECT COUNT(*) AS n FROM "{table}"')
        rows = res.get("rows") or []
        return int(rows[0]["n"])
    return count


def run_phase(
    phase: LivePhase | str,
    *,
    grant: LiveGrant,
    workspace: pathlib.Path,
    repo_root: pathlib.Path | None = None,
    window_rows: int | None = None,
    execute_export: bool = False,
    execute_prepare: bool = False,
    at: dt.datetime | None = None,
    d1_client: ReadOnlyD1Client | None = None,
    identity_payloads: Mapping[str, Any] | None = None,
    count_fn: Callable[[str], int] | None = None,
    runner: LiveWranglerRunner | None = None,
    query_fn: Callable[[str], list[dict]] | None = None,
    bounds: Mapping[str, tuple[int, int]] | None = None,
    reverse_bounds: Mapping[str, tuple[int, int, int]] | None = None,
    bounds_out: str | pathlib.Path | None = None,
    reverse_bounds_out: str | pathlib.Path | None = None,
    restore_dir_path: str | pathlib.Path | None = None,
    resume_from_slice: int = 1,
) -> dict:
    """Execute an allowed phase; mutating phases are gated by proof."""
    resolved = assert_phase_executable(phase)
    if resolved is LivePhase.PREFLIGHT:
        return preflight(
            grant, workspace=workspace, repo_root=repo_root, at=at,
            d1_client=d1_client, identity_payloads=identity_payloads,
            bounds=bounds,
        )
    if resolved is LivePhase.PREPARE:
        if runner is None:
            raise LiveAuthorizationError(
                "prepare needs a live bookkeeping runner")
        return prepare_migrations_tracking(
            grant, runner=runner, execute=execute_prepare, at=at)
    if resolved is LivePhase.BOOKMARK:
        if runner is None:
            raise LiveAuthorizationError(
                "bookmark needs a live read-scoped runner")
        payload = read_time_travel_bookmark(grant, runner=runner)
        rehearsal().append_phase_receipt(
            pathlib.Path(workspace), "bookmark", payload)
        return payload
    if resolved is LivePhase.BOUNDS:
        if query_fn is None:
            raise LiveAuthorizationError(
                "bounds needs a read-only query_fn (the cf run read front door)")
        migration = pathlib.Path(repo_root or REPO_ROOT) / MIGRATION_REL
        revert = pathlib.Path(repo_root or REPO_ROOT) / REVERT_REL
        forward = collect_readonly_bounds(query_fn, migration)
        reverse = collect_readonly_reverse_bounds(query_fn, revert)
        fpath = pathlib.Path(bounds_out).expanduser() if bounds_out else (
            pathlib.Path(workspace) / "readonly-bounds.json")
        rpath = (pathlib.Path(reverse_bounds_out).expanduser()
                 if reverse_bounds_out else
                 pathlib.Path(workspace) / "readonly-reverse-bounds.json")
        fpath.write_text(json.dumps(
            {k: [v[0], v[1]] for k, v in forward.items()}, indent=2) + "\n",
            encoding="utf-8")
        rpath.write_text(json.dumps(
            {k: [v[0], v[1], v[2]] for k, v in reverse.items()}, indent=2)
            + "\n", encoding="utf-8")
        payload = {
            "phase": resolved.value,
            "read_only": True,
            "forward_bounds_path": str(fpath),
            "reverse_bounds_path": str(rpath),
            "forward_bounds": {k: list(v) for k, v in forward.items()},
            "reverse_bounds": {k: list(v) for k, v in reverse.items()},
            "forward_tables": len(forward),
            "reverse_tables": len(reverse),
            "fresh_evidence": "plans must be regenerated from these fresh "
                              "bounds and re-pinned before apply",
            "completed_at_utc": now_iso(),
        }
        rehearsal().append_phase_receipt(
            pathlib.Path(workspace), "bounds", payload)
        return payload
    if resolved is LivePhase.PLAN:
        assert_approved_sql(grant, repo_root)
        plan = build_forward_plan(
            grant, workspace, window_rows=window_rows,
            source_sha256=sha256_file((pathlib.Path(repo_root or REPO_ROOT)
                                       / MIGRATION_REL)),
            query_fn=query_fn, bounds=bounds,
        )
        order = assert_plan_gate_order(plan)
        return {
            "phase": resolved.value,
            "plan_path": str(_force_plan_path(workspace, "forward-split")),
            "plan_file_sha256": plan_sha256(workspace, "forward-split"),
            "plan_content_sha256": plan_content_sha256(
                workspace, "forward-split"),
            "slices_total": len(plan["slices"]),
            "gate_order": order,
            "apply_phases": sorted(p.value for p in APPLY_PHASES),
            "completed_at_utc": now_iso(),
        }
    if resolved is LivePhase.PLAN_REVERSE:
        assert_approved_sql(grant, repo_root)
        plan = build_reverse_plan(
            grant, workspace, window_rows=window_rows,
            source_sha256=sha256_file((pathlib.Path(repo_root or REPO_ROOT)
                                       / REVERT_REL)),
            bounds=reverse_bounds,
        )
        order = assert_reverse_plan_gate_order(plan)
        return {
            "phase": resolved.value,
            "plan_path": str(_force_plan_path(workspace, "reverse-split")),
            "plan_file_sha256": plan_sha256(workspace, "reverse-split"),
            "plan_content_sha256": plan_content_sha256(
                workspace, "reverse-split"),
            "slices_total": len(plan["slices"]),
            "gate_order": order,
            "completed_at_utc": now_iso(),
        }
    if resolved is LivePhase.EXPORT_BASELINE:
        return prepare_readonly_export(
            grant, workspace=workspace, runner=runner,
            execute=execute_export, at=at,
        )
    if resolved is LivePhase.LOCAL_VERIFY:
        return local_verify_restore(
            grant, workspace=workspace, restore_dir_path=restore_dir_path)
    if resolved is LivePhase.VERIFY_FORWARD:
        if count_fn is None and d1_client is not None:
            count_fn = _count_fn_from_client(d1_client)
        if count_fn is None:
            raise LiveAuthorizationError(
                "verify-forward needs a read-only count_fn or D1 client")
        return verify_forward_readonly(
            count_fn=count_fn,
            expected_counts=grant.baseline.table_counts)
    if resolved is LivePhase.APPLY_FORWARD:
        if runner is None:
            raise LiveAuthorizationError(
                "apply-forward needs a live wrangler runner")
        return apply_forward(
            grant, workspace=workspace, runner=runner, repo_root=repo_root,
            bounds=bounds, query_fn=query_fn, window_rows=window_rows,
            resume_from_slice=resume_from_slice, at=at,
            identity_payloads=identity_payloads)
    if resolved is LivePhase.APPLY_REVERSE:
        if runner is None:
            raise LiveAuthorizationError(
                "apply-reverse needs a live wrangler runner")
        return apply_reverse(
            grant, workspace=workspace, runner=runner, repo_root=repo_root,
            bounds=reverse_bounds, window_rows=window_rows,
            resume_from_slice=resume_from_slice, at=at,
            identity_payloads=identity_payloads)
    raise LivePhaseRefusedError(f"phase {resolved.value!r} is not dispatchable")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _load_bounds(path: str | None) -> dict[str, tuple[int, int]] | None:
    if not path:
        return None
    raw = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
    return {str(k): (int(v[0]), int(v[1])) for k, v in raw.items()}


def _load_reverse_bounds(
    path: str | None
) -> dict[str, tuple[int, int, int]] | None:
    if not path:
        return None
    raw = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
    return {str(k): (int(v[0]), int(v[1]), int(v[2])) for k, v in raw.items()}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="typed exact-target live D1 adoption adapter (issue #13)")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--grant", required=True, help="path to the grant JSON")
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--phase", default=LivePhase.PREFLIGHT.value,
                        choices=[p.value for p in LIVE_PHASES])
    parser.add_argument("--window-rows", type=int, default=None)
    parser.add_argument(
        "--execute-export", action="store_true",
        help="actually run the read-only export (requires an open window)")
    parser.add_argument(
        "--execute-prepare", action="store_true",
        help="create Wrangler's own d1_migrations table when absent (requires "
             "an open window); without it the phase only reports the state")
    parser.add_argument(
        "--bounds-out", default=None,
        help="bounds: where to write the forward readonly bounds JSON "
             "(default <workspace>/readonly-bounds.json)")
    parser.add_argument(
        "--reverse-bounds-out", default=None,
        help="bounds: where to write the reverse readonly bounds JSON "
             "(default <workspace>/readonly-reverse-bounds.json)")
    parser.add_argument(
        "--restore-dir", default=None,
        help="local-verify: adjacent artifact directory for the restored "
             "SQLite (default <workspace>/snapshots)")
    parser.add_argument(
        "--bounds-json", default=None,
        help="plan/apply-forward: read-only collected source bounds as a JSON "
             "map of table -> [min_rowid, count]; reproduces the proven "
             "135-slice windowing")
    parser.add_argument(
        "--reverse-bounds-json", default=None,
        help="plan-reverse/apply-reverse: read-only preimage bounds as a JSON "
             "map of table -> [min_rowid, max_rowid, count]; reproduces the "
             "proven 106-slice windowing")
    parser.add_argument(
        "--resume-from-slice", type=int, default=1,
        help="apply-forward/apply-reverse: resume at this slice file number "
             "(content-addressed plan binding is still enforced)")
    parser.add_argument(
        "--identity-json", default=None,
        help="apply-forward/apply-reverse: read-only product-native identity "
             "payloads (script_name/settings_json/deployments_json/"
             "version_bindings/health_json) used to verify the Worker release "
             "is unchanged after the marker")
    return parser


def _load_identity(path: str | None) -> dict | None:
    if not path:
        return None
    return json.loads(pathlib.Path(path).expanduser().read_text(
        encoding="utf-8"))


def _live_runner_for(grant: LiveGrant, workspace: pathlib.Path,
                    phase: LivePhase, *, scope: str = "write") -> LiveWranglerRunner:
    """Build the typed exact-target runner (local config/env only).

    `scope="read"` routes through the `cf run read` front door and never
    loads the repository's write token; `scope="write"` uses the
    workers-deploy capability for the reviewed apply.
    """
    if scope == "read":
        env, env_audit = build_readonly_env(workspace)
    else:
        env, env_audit = build_live_env(workspace)
    config_path = write_live_config(workspace, grant)
    journal = LiveCommandJournal(workspace)
    runner = LiveWranglerRunner(
        grant=grant, workspace=workspace, env=env, cwd=str(WORKER_DIR),
        config_path=config_path, journal=journal, phase=phase.value,
        scope=scope)
    runner.env_audit = env_audit  # informational, not a credential
    return runner


def _readonly_client_for(grant: LiveGrant, workspace: pathlib.Path,
                         phase: LivePhase) -> ReadOnlyD1Client:
    """A read-only D1 client backed by the read-scoped wrangler runner."""
    runner = _live_runner_for(grant, workspace, phase, scope="read")
    return ReadOnlyD1Client(
        account_id=grant.target.account_id, db_uuid=grant.target.db_uuid,
        token="", runner=runner)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    workspace = pathlib.Path(args.workspace).expanduser().resolve()
    (workspace / "receipts").mkdir(parents=True, exist_ok=True)
    grant = LiveGrant.load(pathlib.Path(args.grant).expanduser())
    repo_root = (pathlib.Path(args.repo_root).expanduser()
                 if args.repo_root else None)
    bounds = _load_bounds(args.bounds_json)
    reverse_bounds = _load_reverse_bounds(args.reverse_bounds_json)
    identity_payloads = _load_identity(args.identity_json)
    try:
        resolved = assert_phase_allowed(args.phase)
        runner: LiveWranglerRunner | None = None
        if resolved in APPLY_PHASES or resolved in PREPARE_PHASES:
            runner = _live_runner_for(grant, workspace, resolved, scope="write")
        elif resolved in (LivePhase.EXPORT_BASELINE,
                          LivePhase.BOOKMARK, LivePhase.BOUNDS,
                          LivePhase.VERIFY_FORWARD):
            runner = _live_runner_for(grant, workspace, resolved, scope="read")
        d1_client: ReadOnlyD1Client | None = None
        query_fn: Callable[[str], list[dict]] | None = None
        if resolved in (LivePhase.BOUNDS, LivePhase.VERIFY_FORWARD):
            d1_client = _readonly_client_for(grant, workspace, resolved)
            query_fn = lambda sql: d1_client.query(sql).get("rows") or []
        payload = run_phase(
            resolved, grant=grant, workspace=workspace,
            repo_root=repo_root, window_rows=args.window_rows,
            execute_export=args.execute_export,
            execute_prepare=args.execute_prepare,
            bounds=bounds, reverse_bounds=reverse_bounds, runner=runner,
            resume_from_slice=args.resume_from_slice,
            identity_payloads=identity_payloads,
            d1_client=d1_client, query_fn=query_fn,
            bounds_out=args.bounds_out, reverse_bounds_out=args.reverse_bounds_out,
            restore_dir_path=args.restore_dir)
    except LiveApplyHeldError as exc:
        print(f"HELD: {exc}", file=sys.stderr)
        return 3
    except LiveAdoptionError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    receipt = workspace / "receipts" / f"{args.phase}-receipt.json"
    receipt.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0 if payload.get(
        "preflight_pass", payload.get("passed", True)) else 1


if __name__ == "__main__":
    sys.exit(main())
