#!/usr/bin/env python3
"""Guarded canonical SQLite staged adoption for the 2026-08 obsolete-field lane.

Issue #13 / Tom grant ``c6037200392`` authorizes the migrations with a fresh
verified rollback, a sole writer and the reviewed runner. This module is the
SQLite half of that run and is deliberately the *only* place that may touch the
canonical path. It is split into a prep role and a window role:

``stage``   Build and fully validate a staged copy of canonical. Canonical is
            opened read-only; the stage is written to an adjacent artifact
            store, NEVER into the canonical data directory and never into a
            ``db-snapshots`` tree. The July prerequisites and the repaired
            August obsolete-field migration are applied through the existing
            library drivers (``apply_2026_08_27_obsolete_fields.migrate``),
            which keep their own copy-only guards. No OCR/import data is
            applied here: the #6 five-thousand-nine-hundred-seventy /
            one-thousand-nine-hundred-eighty-five import is a separate
            authorized transaction that runs *after* the schema is adopted.

``adopt``   The window step. Given an exact grants JSON pinning issue #13,
            the generation-receipt issue (#24), a local writer-lease path, the
            canonical path, the reviewed stage and the staging source
            fingerprint, it:
              * refuses unless the canonical path is the real canonical
                candidate and every sidecar/lease/process/disk/backup/timer gate
                is satisfied;
              * re-reads the *actual* backup-timer state with
                ``systemctl --user is-active`` (the grants ``backup_timer_paused``
                field is only the operator's assertion), and repeats the
                writer/sidecar/backup/timer/disk checks inside the fence;
              * takes a local writer lease and a SQLite ``BEGIN IMMEDIATE``
                writer fence, so a second writer or a detached importer fails
                fast instead of racing;
              * takes a FRESH verified rollback snapshot of canonical before
                anything can be replaced, and proves its logical fingerprint
                equals the staging source;
              * re-validates the reviewed stage against that snapshot
                (records, warnings, indexes, preimages, schema markers) and
                fails closed unless each intended index narrowing recorded the
                exact wide pre-migration definition in
                ``migration_20260827_index_preimage``;
              * persists an immutable, fsynced pre-swap intent (rollback image
                identity + pre/post swap sha256) *before* the swap, so a swap
                that succeeds without a finalized adoption receipt is still
                recoverable;
              * copies the stage to a same-directory temp file and atomically
                ``os.replace``s it onto canonical, then fsyncs the file and
                the directory;
              * retains the original as a dated artifact-store image, keeps
                the two-wide-index provenance preimages in the adopted DB and
                writes a generation receipt for issue #24.

``restore`` Roll back an adoption from the retained rollback image, under the
            same lease/fence/sidecar/timer gates, restoring the original bytes.
            It uses the finalized adoption receipt when present and otherwise
            the durable pre-swap intent, and refuses a rollback image that is
            not the recorded original or a canonical that is not the recorded
            adopted generation.

The writer lease, ``BEGIN IMMEDIATE`` fence and ``/proc`` scan bind cooperating
processes only. A non-cooperating writer that opens the canonical path between
the fence scan and ``os.replace`` can still acquire the orphaned inode after the
fence releases; no small delay or lock removes that without the writer's
cooperation, and the rescans only narrow the sub-second window. Adoption relies
on the attested captain maintenance window, not on a universal no-writer
guarantee.

There is intentionally **no** broad production/force flag. The only thing that
unlocks a canonical write is a grants JSON that pins the authorized issue IDs,
the canonical path, the source fingerprint and the local lease path. The
existing copy-only guards (``_migration_guard``) still reject canonical targets
for every migration driver; this module never calls ``migrate()`` on canonical,
so those guards are never bypassed -- they are the reason the stage exists.

The stage is built from a read-only ``.backup`` and validated before it is even
considered. Nothing here has been run against canonical: the canonical file is
11,674,431,488 bytes at ``<checkout>/ns-government-watch/data/ns-government-watch-v1.sqlite``
with journal mode DELETE, the 2026-07-03 ``foipop_public_representation_schema``
marker, no 2026-07-05 OCR tables and 107 tables. The start remains a captain
window decision.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable

_DIR = Path(__file__).resolve().parent


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_guard = _load_module("_migration_guard", _DIR / "_migration_guard.py")
_august = _load_module("apply_2026_08_27_obsolete_fields", _DIR / "apply_2026_08_27_obsolete_fields.py")
_revert = _load_module("revert_2026_08_27_obsolete_fields", _DIR / "revert_2026_08_27_obsolete_fields.py")

assert_safe_target = _guard.assert_safe_target
canonical_candidate_paths = _guard.canonical_candidate_paths
RETIRED_STEMS = tuple(_august.RETIRED_STEMS)
normalized_index_sql = _revert.normalized_index_sql

GRANTS_SCHEMA = "foipop-canonical-staged-adoption-grants/v1"
STAGE_RECEIPT_SCHEMA = "foipop-canonical-staged-adoption-stage/v1"
PRE_SWAP_INTENT_SCHEMA = "foipop-canonical-staged-adoption-pre-swap-intent/v1"
ADOPTION_RECEIPT_SCHEMA = "foipop-canonical-staged-adoption-adoption/v1"
RESTORE_RECEIPT_SCHEMA = "foipop-canonical-staged-adoption-restore/v1"
GENERATION_RECEIPT_SCHEMA = "foipop-canonical-staged-adoption-generation/v1"

AUTHORIZED_ISSUE_NUMBER = 13
GENERATION_RECEIPT_ISSUE = 24
GENERATION_RECEIPT_REPO = "ThomasMcCrossin/foipop-platform"

JULY_MIGRATION_SQLS = (
    _DIR / "2026-07-05_foipop_structured_redactions.sql",
    _DIR / "2026-07-05_foipop_ocr_consensus.sql",
)
JULY_PREREQ_TABLES = tuple(_august.REQUIRED_PREREQ_TABLES)
JULY_SCHEMA_INFO_KEYS = (
    "foipop_ocr_consensus_schema",
    "foipop_structured_redaction_schema",
    "foipop_structured_artifact_schema",
)
AUGUST_MARKER = _august.MARKER
AUGUST_REVISION_MARKER = _august.REVISION_MARKER
AUGUST_VALUE = _august.MIGRATION_VALUE

COLUMN_PREIMAGE_TABLE = _august.COLUMN_PREIMAGE_TABLE
COLUMN_SPEC_TABLE = _august.COLUMN_SPEC_TABLE
INDEX_PREIMAGE_TABLE = _august.INDEX_PREIMAGE_TABLE
PREIMAGE_TABLE_PREFIX = _august.PREIMAGE_TABLE_PREFIX

WARNING_COLUMNS = ("public_warning", "confidence_bucket", "ocr_quality")

# Tables whose content the migration is allowed to change. ``schema_info``
# gains the July/August schema markers; every other pre-existing table must
# keep its exact records. Preimage tables are created fresh and are excluded
# from the untouched-table comparison.
INTENDED_CHANGED_TABLES = {"schema_info"}

# The August apply recreates two legacy-column indexes under the same names
# with the obsolete column removed. Those two narrowings are the only allowed
# in-place index-definition changes; every other pre-existing index must be
# byte-identical or recorded in migration_20260827_index_preimage.
INTENDED_NARROWED_INDEXES = {
    "idx_foipop_pages_vision":
        "CREATE INDEX IF NOT EXISTS idx_foipop_pages_vision ON foipop_pages(needs_vision_pass)",
    "idx_foipop_search_chunks_filters":
        "CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_filters "
        "ON foipop_search_chunks(text_source, confidence_bucket, needs_vision_pass)",
}

BACKUP_OWNED_PARTS = ("db-snapshots",)
CANONICAL_DIR_MARKER = "ns-foi/ns-government-watch/data"
REMOTE_FSTYPES = {"nfs", "nfs4", "cifs", "smb3", "9p", "ceph", "glusterfs"}
REMOTE_FSTYPE_PREFIXES = ("fuse.rclone", "fuse.sshfs", "fuse.s3fs", "fuse.gcsfuse")

# Disk floor = a conservative fixed reserve PLUS the actual working set the
# adopt allocates. At adopt, canonical and the reviewed stage already exist on
# disk; the only new bytes are the fresh byte rollback image and the
# same-directory temp copy of the stage, i.e. 2 x the canonical database. This
# replaces the earlier flat 120 GiB floor, which came from reading the ~125 GB
# host headroom as if it were the reserve and left almost no slack.
DISK_RESERVE_BYTES = 32 * 1024 ** 3
DEFAULT_REQUIRED_FREE_BYTES = DISK_RESERVE_BYTES
WORKING_SET_DB_COPIES = 2

# Pinned OCR literals the staged schema must admit verbatim. The #6 shard-0012
# evidence stores 'agreement_gate' on 1,985 rows; the importer preserves the
# stored value and must never rewrite it to the renamed 'engine_agreement'.
PINNED_CHECK_TYPE_LITERALS = ("agreement_gate", "engine_agreement")
CHECK_TYPE_TABLE = "foipop_text_quality_checks"
CHECK_TYPE_COLUMN = "check_type"
DEFAULT_BACKUP_TIMER_UNIT = os.environ.get("FOIPOP_BACKUP_TIMER_UNIT")  # no default: unset refuses

# The actual-state timer query. ``backup_timer_paused: true`` in the grants is
# an assertion by the operator that the captain paused the timer; these are the
# systemd states that mean the timer is genuinely still armed. Any other read
# (a paused ``inactive`` timer, or the ``inactive`` a missing unit reports) is
# recorded and allowed.
SYSTEMCTL_BIN = "systemctl"
TIMER_ACTIVE_STATES = {"active", "activating", "reloading"}

# B4 residual, stated honestly rather than promised away: the writer lease,
# BEGIN IMMEDIATE fence and /proc scan bind cooperating processes only. No small
# delay or lock is stronger than that without the writer's cooperation, and the
# pre/in-fence rescans only narrow the sub-second window. Adoption relies on the
# attested captain maintenance window, not on a universal no-writer guarantee.
COOPERATIVE_WRITER_NOTE = (
    "The writer lease, BEGIN IMMEDIATE fence and /proc writer scan bind "
    "cooperating processes only. A non-cooperating writer that opens the "
    "canonical path between the fence scan and os.replace can still acquire "
    "the orphaned inode after the fence releases; no small delay or lock "
    "removes that without writer cooperation, and re-scanning only narrows the "
    "sub-second window. Adoption relies on the attested captain maintenance "
    "window, not on a universal no-writer guarantee."
)


class AdoptionRefused(RuntimeError):
    """A gate refused the action. Raised before any mutation whenever possible."""


# ---------------------------------------------------------------------------
# small helpers


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def file_sha256(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def connect_ro(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{Path(database).resolve()}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only = ON")
    return connection


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def table_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [
        str(row[1])
        for row in connection.execute(f"PRAGMA table_info({quote_identifier(table)})")
    ]


def primary_key_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    rows = [
        (int(row[5]), str(row[1]))
        for row in connection.execute(f"PRAGMA table_info({quote_identifier(table)})")
        if row[5]
    ]
    return [name for _, name in sorted(rows)]


def _jsonable(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__blob__": bytes(value).hex()}
    if isinstance(value, float):
        # repr is exact and avoids binary-float JSON rounding across dumps.
        return {"__float__": repr(value)}
    return value


def file_identity(path: Path) -> dict[str, Any]:
    stat = Path(path).stat()
    return {
        "path": str(Path(path).resolve()),
        "size": stat.st_size,
        "device": stat.st_dev,
        "inode": stat.st_ino,
        "mtime_ns": stat.st_mtime_ns,
        "nlink": stat.st_nlink,
    }


# ---------------------------------------------------------------------------
# location guards


def assert_local_path(path: Path, *, what: str = "path") -> None:
    """Refuse a path whose filesystem is remote/FUSE (never a SQLite target)."""
    resolved = Path(path).resolve()
    mount_point, fstype = _mount_for(resolved)
    if fstype in REMOTE_FSTYPES or fstype.startswith(REMOTE_FSTYPE_PREFIXES):
        raise AdoptionRefused(
            f"refusing {what} {resolved}: filesystem {fstype!r} at {mount_point} is "
            "remote/FUSE; canonical SQLite is only ever opened from local disk"
        )


def _mount_for(path: Path) -> tuple[str, str]:
    best_mount, best_type = "/", "unknown"
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:  # pragma: no cover - defensive
        return best_mount, best_type
    text = str(path)
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount_point = parts[1].replace("\\040", " ")
        if text == mount_point or text.startswith(mount_point.rstrip("/") + "/"):
            if len(mount_point) >= len(best_mount):
                best_mount, best_type = mount_point, parts[2]
    return best_mount, best_type


def assert_safe_artifact_location(path: Path, *, what: str = "artifact path") -> None:
    """Refuse receipts/rollback images under db-snapshots or the canonical dir."""
    resolved = Path(path).resolve()
    lowered = str(resolved).lower()
    for part in BACKUP_OWNED_PARTS:
        if part in resolved.parts:
            raise AdoptionRefused(
                f"refusing {what} {resolved}: paths under {part}/ are backup-owned "
                "and only receive files from the guarded backup runbook"
            )
    if CANONICAL_DIR_MARKER in lowered:
        raise AdoptionRefused(
            f"refusing {what} {resolved}: canonical checkout data directory is not "
            "an artifact store"
        )
    assert_local_path(resolved, what=what)


def fsync_directory(path: Path) -> None:
    """Fsync a directory so a rename into it survives a crash."""
    dir_fd = os.open(str(Path(path)), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def write_json(path: Path, payload: Any) -> None:
    """Atomically write a receipt and fsync it (and its directory) to disk.

    Recovery depends on the pre-swap intent and rollback identity being durable
    before the canonical swap, so a receipt is only considered written once the
    file contents and the containing directory entry are fsynced.
    """
    assert_safe_artifact_location(path, what="receipt")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with open(temporary, "rb+") as handle:
        os.fsync(handle.fileno())
    temporary.replace(path)
    fsync_directory(path.parent)


# ---------------------------------------------------------------------------
# schema discovery and snapshots


def discover_removed_columns(connection: sqlite3.Connection) -> dict[str, list[str]]:
    """Retired quote-safety / legacy-marker columns, by table.

    Mirrors ``apply_2026_08_27_obsolete_fields.discover_legacy_columns`` so the
    stage validation and the driver cannot disagree about what is removed.
    """
    found: dict[str, list[str]] = {}
    for table in sorted(table_names(connection)):
        if table.startswith("migration_20260827_"):
            continue
        present = table_columns(connection, table)
        legacy = sorted(
            {column for column in present for stem in RETIRED_STEMS if stem in column}
        )
        if legacy:
            found[table] = legacy
    return found


def dropped_legacy_tables(connection: sqlite3.Connection) -> list[str]:
    present = table_names(connection)
    return [
        _august.decoded(encoded)
        for encoded in _august._LEGACY_TABLES_TO_DROP
        if _august.decoded(encoded) in present
    ]


def check_in_domain(
    connection: sqlite3.Connection,
    table: str,
    column: str,
) -> set[str] | None:
    """Return the literal ``column IN (...)`` CHECK domain from the live schema.

    Mirrors the #6 importer's readiness reader so the stage and the importer
    cannot disagree about what the target CHECK admits: the domain is parsed
    from ``sqlite_master`` rather than assumed from a constant, so a renamed
    enum value is caught against the actual staged schema.
    """
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if row is None or not row[0]:
        return None
    match = re.search(
        rf"\bCHECK\s*\([^()]*?\b{re.escape(column)}\b\s+IN\s*\(([^()]*)\)",
        str(row[0]),
        re.IGNORECASE | re.DOTALL,
    )
    if match is None:
        return None
    return {
        literal.group(1)
        for literal in re.finditer(r"'((?:[^']|'')*)'", match.group(1))
    }


def schema_import_readiness(connection: sqlite3.Connection) -> list[str]:
    """Problems keeping the staged schema from accepting the pinned import.

    Empty list means the stage is schema-import-ready for the #6 pinned OCR
    evidence: the ``foipop_text_quality_checks.check_type`` CHECK domain admits
    every pinned literal verbatim. Callers fail closed on a non-empty result
    rather than letting the import die mid-apply on ``CHECK constraint failed``.
    """
    problems: list[str] = []
    if CHECK_TYPE_TABLE not in table_names(connection):
        problems.append(
            f"{CHECK_TYPE_TABLE} is missing; the 2026-07-05 OCR prerequisites did not apply"
        )
        return problems
    domain = check_in_domain(connection, CHECK_TYPE_TABLE, CHECK_TYPE_COLUMN)
    if domain is None:
        problems.append(
            f"{CHECK_TYPE_TABLE}.{CHECK_TYPE_COLUMN} has no literal IN (...) CHECK "
            "domain to verify against the pinned import literals"
        )
        return problems
    missing = sorted(literal for literal in PINNED_CHECK_TYPE_LITERALS if literal not in domain)
    if missing:
        problems.append(
            f"{CHECK_TYPE_TABLE}.{CHECK_TYPE_COLUMN} CHECK domain rejects {missing}; "
            "extend the domain losslessly (preserve the stored value) or withhold the import"
        )
    return problems


def warning_histograms(connection: sqlite3.Connection) -> dict[str, dict[str, int]]:
    histograms: dict[str, dict[str, int]] = {}
    for table in sorted(table_names(connection)):
        columns = set(table_columns(connection, table))
        for column in WARNING_COLUMNS:
            if column not in columns:
                continue
            counts: dict[str, int] = {}
            for value, count in connection.execute(
                f"SELECT {quote_identifier(column)}, COUNT(*) FROM "
                f"{quote_identifier(table)} GROUP BY {quote_identifier(column)}"
            ):
                key = "__null__" if value is None else str(value)
                counts[key] = int(count)
            histograms[f"{table}.{column}"] = counts
    return histograms


def explicit_index_definitions(connection: sqlite3.Connection) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, sql in connection.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type = 'index' AND name IS NOT NULL AND sql IS NOT NULL"
    ):
        out[str(name)] = normalized_index_sql(str(sql)) or ""
    return out


def index_preimage_definitions(connection: sqlite3.Connection) -> dict[str, str]:
    """Wide index definitions the August apply recorded for reversal.

    Empty when the preimage table is absent (for example a stage built by a
    driver regression that never recorded a row), which callers must treat as
    "reversal would be lossy" rather than "nothing to check".
    """
    if INDEX_PREIMAGE_TABLE not in table_names(connection):
        return {}
    return {
        str(row[0]): normalized_index_sql(str(row[1])) or ""
        for row in connection.execute(
            f"SELECT index_name, index_sql FROM {quote_identifier(INDEX_PREIMAGE_TABLE)}"
        )
    }


def logical_records(
    connection: sqlite3.Connection,
    *,
    removed: dict[str, list[str]],
    skip_tables: Iterable[str] = (),
) -> dict[str, dict[str, Any]]:
    """PK-ordered full-row digests over the columns that survive the migration.

    Tables without a PRIMARY KEY are ordered by rowid; ``ALTER TABLE DROP
    COLUMN`` never changes rowids, so the digest is stable across the apply.
    """
    skip = set(skip_tables)
    out: dict[str, dict[str, Any]] = {}
    for table in sorted(table_names(connection)):
        if table.startswith("migration_20260827_") or table in skip:
            continue
        removed_here = set(removed.get(table, []))
        columns = [
            column for column in table_columns(connection, table) if column not in removed_here
        ]
        if not columns:
            out[table] = {"rows": 0, "sha256": None, "columns": [], "order_by": []}
            continue
        order = primary_key_columns(connection, table) or ["rowid"]
        select = ", ".join(quote_identifier(column) for column in columns)
        order_by = ", ".join(quote_identifier(column) for column in order)
        digest = hashlib.sha256()
        count = 0
        cursor = connection.execute(
            f"SELECT {select} FROM {quote_identifier(table)} ORDER BY {order_by}"
        )
        for row in cursor:
            count += 1
            digest.update(canonical_json([_jsonable(value) for value in row]).encode())
            digest.update(b"\n")
        out[table] = {
            "rows": count,
            "sha256": digest.hexdigest(),
            "columns": columns,
            "order_by": order,
        }
    return out


def snapshot_database(
    path: Path,
    *,
    removed: dict[str, list[str]],
    skip_tables: Iterable[str] = (),
    hash_file: bool = True,
) -> dict[str, Any]:
    path = Path(path).resolve()
    before_stat = file_identity(path)
    connection = connect_ro(path)
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        quick = str(connection.execute("PRAGMA quick_check").fetchone()[0])
        fk = [list(row) for row in connection.execute("PRAGMA foreign_key_check")]
        tables = table_names(connection)
        counts = {
            table: int(connection.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()[0])
            for table in sorted(tables)
        }
        table_schema = {
            str(row[0]): str(row[1])
            for row in connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table'"
            )
        }
        indexes = explicit_index_definitions(connection)
        warnings = warning_histograms(connection)
        records = logical_records(connection, removed=removed, skip_tables=skip_tables)
        markers = {
            str(row[0]): str(row[1])
            for row in connection.execute(
                "SELECT key, value FROM schema_info WHERE key LIKE 'foipop_%schema%' "
                "OR key LIKE 'foipop_obsolete%'"
            )
        }
    finally:
        connection.close()
    after_stat = file_identity(path)
    if hash_file and {k: before_stat[k] for k in ("size", "mtime_ns", "inode")} != {
        k: after_stat[k] for k in ("size", "mtime_ns", "inode")
    }:
        raise AdoptionRefused(
            f"refusing snapshot of {path}: file changed while it was being read"
        )
    snapshot: dict[str, Any] = {
        "path": str(path),
        "identity": before_stat,
        "sha256": file_sha256(path) if hash_file else None,
        "integrity_check": integrity,
        "quick_check": quick,
        "foreign_key_check": fk,
        "table_count": len(tables),
        "counts": counts,
        "table_schema": table_schema,
        "indexes": indexes,
        "warnings": warnings,
        "logical_records": records,
        "schema_markers": markers,
    }
    return snapshot


def _preimage_row_count(connection: sqlite3.Connection, table: str) -> int:
    if table not in table_names(connection):
        return -1
    return int(connection.execute(
        f"SELECT COUNT(*) FROM {quote_identifier(table)}"
    ).fetchone()[0])


# ---------------------------------------------------------------------------
# validation


def _fail(message: str) -> None:
    raise AdoptionRefused(message)


def verify_narrowed_index_preimages(
    before_indexes: dict[str, str],
    index_preimages: dict[str, str],
) -> list[dict[str, str]]:
    """Fail closed unless each intended narrowing captured its wide definition.

    The August apply recreates two legacy-column indexes under their original
    names with the obsolete column removed. The only way to reverse that
    in-place narrowing (``revert_2026_08_27_obsolete_fields``) is the wide
    definition in ``migration_20260827_index_preimage``. A missing row, or a
    row that is not the exact pre-migration definition, makes the stage's
    "reversible narrowing" claim false, so this raises before any adoption.
    """
    proofs: list[dict[str, str]] = []
    for name in sorted(INTENDED_NARROWED_INDEXES):
        if name not in before_indexes:
            # A narrowing presupposes a wide index existed; a fresh create was
            # never at risk of losing a definition.
            continue
        wide_preimage = index_preimages.get(name)
        if wide_preimage is None:
            _fail(
                f"intended narrowing {name} has no wide original definition in "
                f"{INDEX_PREIMAGE_TABLE}; reversal would be lossy"
            )
        if wide_preimage != before_indexes[name]:
            _fail(
                f"intended narrowing {name} recorded wide preimage "
                f"{wide_preimage!r} != the pre-migration definition "
                f"{before_indexes[name]!r}; reversal would be lossy"
            )
        proofs.append({"index": name, "wide_preimage": wide_preimage})
    return proofs


def validate_transition(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    removed: dict[str, list[str]],
    dropped_tables: list[str],
) -> dict[str, Any]:
    """Prove the staged apply preserved every untouched record/warning/index.

    Raises ``AdoptionRefused`` with the exact failing table/column. The result
    is stored in the stage receipt as the transition proof.
    """
    checks: dict[str, Any] = {
        "rows_unchanged": [],
        "warnings_unchanged": [],
        "logical_records_unchanged": [],
        "indexes_unchanged": [],
        "indexes_narrowed_intended": [],
        "wide_index_preimages": [],
        "indexes_preimaged": [],
        "dropped_tables_preimaged": [],
        "removed_columns": sorted(
            f"{table}.{column}" for table, columns in removed.items() for column in columns
        ),
    }

    if after["integrity_check"] != "ok" or after["quick_check"] != "ok":
        _fail(
            f"staged copy fails integrity_check/quick_check: "
            f"{after['integrity_check']!r}/{after['quick_check']!r}"
        )
    if after["foreign_key_check"]:
        _fail(f"staged copy has foreign_key_check violations: {after['foreign_key_check'][:5]}")
    for key in JULY_SCHEMA_INFO_KEYS:
        if key not in after["schema_markers"]:
            _fail(f"staged copy is missing July schema marker {key}")
    if after["schema_markers"].get(AUGUST_MARKER, "").split(".")[0] != AUGUST_VALUE:
        _fail(f"staged copy is missing the {AUGUST_MARKER} marker")
    if AUGUST_REVISION_MARKER not in after["schema_markers"]:
        _fail(f"staged copy is missing the {AUGUST_REVISION_MARKER} marker")

    dropped = set(dropped_tables)
    for table, count in before["counts"].items():
        if table in dropped or table in INTENDED_CHANGED_TABLES:
            continue
        if after["counts"].get(table) != count:
            _fail(
                f"record count changed for untouched table {table}: "
                f"{count} -> {after['counts'].get(table)}"
            )
        checks["rows_unchanged"].append(table)

    for table, record in before["logical_records"].items():
        if table in dropped or table in INTENDED_CHANGED_TABLES:
            continue
        if after["logical_records"].get(table) != record:
            _fail(f"logical record fingerprint changed for untouched table {table}")
        checks["logical_records_unchanged"].append(table)

    for key, histogram in before["warnings"].items():
        if after["warnings"].get(key) != histogram:
            _fail(
                f"warning distribution changed for {key}: {histogram} -> "
                f"{after['warnings'].get(key)}"
            )
        checks["warnings_unchanged"].append(key)

    dropped = set(dropped_tables)
    preimage_conn = connect_ro(Path(after["path"]))
    try:
        names = table_names(preimage_conn)
        index_preimages = index_preimage_definitions(preimage_conn)
        specs = {
            (str(row[0]), str(row[1]))
            for row in preimage_conn.execute(
                f"SELECT table_name, column_name FROM {quote_identifier(COLUMN_SPEC_TABLE)}"
            )
        } if COLUMN_SPEC_TABLE in names else set()
        value_rows = int(preimage_conn.execute(
            f"SELECT COUNT(*) FROM {quote_identifier(COLUMN_PREIMAGE_TABLE)}"
        ).fetchone()[0]) if COLUMN_PREIMAGE_TABLE in names else 0
        dropped_preimage_counts = {
            table: _preimage_row_count(preimage_conn, PREIMAGE_TABLE_PREFIX + table)
            for table in before["counts"]
            if table in dropped
        }
        leftover = [
            f"{table}.{column}"
            for table, columns in discover_removed_columns(preimage_conn).items()
            for column in columns
        ]
    finally:
        preimage_conn.close()

    for table, columns in removed.items():
        for column in columns:
            if (table, column) not in specs:
                _fail(f"removed column {table}.{column} has no preimage spec row")
        if after["logical_records"].get(table) is not None:
            # The table survives; its surviving-column digest was compared above.
            pass

    expected_value_rows = sum(
        before["counts"].get(table, 0) for table, _column in specs
    )
    if value_rows != expected_value_rows:
        _fail(
            f"removed-column preimage rows {value_rows} != expected {expected_value_rows} "
            "(every removed (table,row,column) must be recoverable)"
        )
    checks["removed_column_preimage_rows"] = value_rows

    for table, count in before["counts"].items():
        if table not in dropped:
            continue
        preimage = PREIMAGE_TABLE_PREFIX + table
        pre_rows = dropped_preimage_counts.get(table, -1)
        if pre_rows != count:
            _fail(
                f"dropped table {table} preimage {preimage} has {pre_rows} rows, "
                f"not the {count} removed"
            )
        checks["dropped_tables_preimaged"].append({"table": table, "rows": count})

    # B1: the wide pre-migration definition of every intended narrowing must be
    # captured, or the stage's "reversible narrowing" proof is false. This runs
    # before the swap (build_stage here, and again in validate_stage_against).
    checks["wide_index_preimages"] = verify_narrowed_index_preimages(
        before["indexes"], index_preimages
    )

    for name, definition in before["indexes"].items():
        if name in INTENDED_NARROWED_INDEXES:
            expected_narrow = normalized_index_sql(INTENDED_NARROWED_INDEXES[name])
            if after["indexes"].get(name) != expected_narrow:
                _fail(
                    f"index {name} is neither preserved nor narrowed to the intended "
                    f"definition; got {after['indexes'].get(name)!r}"
                )
            checks["indexes_narrowed_intended"].append(name)
        elif name in after["indexes"]:
            if after["indexes"][name] != definition:
                _fail(f"index definition changed for untouched index {name}")
            checks["indexes_unchanged"].append(name)
        elif name in index_preimages:
            checks["indexes_preimaged"].append(name)
        else:
            _fail(
                f"pre-existing index {name} disappeared and has no preimage row in "
                f"{INDEX_PREIMAGE_TABLE}"
            )

    if leftover:
        _fail(f"retired columns survived the migration: {leftover[:10]}")

    checks["passed"] = True
    return checks


# ---------------------------------------------------------------------------
# stage


def build_stage(
    *,
    source: Path | str,
    stage_path: Path | str,
    receipt_dir: Path | str,
    label: str = "canonical",
) -> dict[str, Any]:
    """Build and validate a staged copy of ``source`` (read-only on source).

    The stage destination is guarded like every other migration target: it may
    not be canonical, may not sit in the canonical data directory and may not
    be a hardlink alias of canonical. ``source`` is deliberately allowed to be
    canonical because it is opened read-only.
    """
    source = Path(source).resolve()
    stage_path = Path(stage_path).resolve()
    receipt_dir = Path(receipt_dir).resolve()
    assert_safe_artifact_location(receipt_dir)
    assert_safe_target(stage_path)
    assert_local_path(source, what="staging source")
    if stage_path == source:
        _fail("stage destination and staging source are the same file")
    if stage_path.exists() or stage_path.is_symlink():
        _fail(f"stage destination {stage_path} already exists; refusing to overwrite")
    if not source.exists():
        _fail(f"staging source {source} does not exist")
    if file_identity(source)["nlink"] > 1:
        _fail(f"staging source {source} has hard links; refusing an ambiguous source")

    with connect_ro(source) as probe:
        dropped = dropped_legacy_tables(probe)
        # Columns on tables that are dropped wholesale are recoverable from the
        # full-row preimage, not the column-value preimage; exclude them here so
        # the spec-row expectation matches the driver.
        removed = {
            table: columns
            for table, columns in discover_removed_columns(probe).items()
            if table not in set(dropped)
        }
    before = snapshot_database(source, removed=removed, skip_tables=dropped)

    # 1. Read-only backup. Canonical is never opened for write.
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    origin = connect_ro(source)
    destination = sqlite3.connect(stage_path)
    try:
        origin.backup(destination)
        destination.commit()
    finally:
        destination.close()
        origin.close()
    assert_safe_target(stage_path)

    # 2. The backup itself must be logically faithful to the source. SQLite's
    #    backup API does not promise byte identity (free-page layout can differ),
    #    so fidelity is proved over integrity, schema, counts, warnings and
    #    PK-ordered logical records.
    backup_copy = snapshot_database(stage_path, removed=removed, skip_tables=dropped)
    if backup_copy["integrity_check"] != "ok" or backup_copy["foreign_key_check"]:
        _fail("sqlite .backup copy failed integrity_check/foreign_key_check")
    for label, expected in (
        ("table_schema", before["table_schema"]),
        ("counts", before["counts"]),
        ("warnings", before["warnings"]),
        ("logical_records", before["logical_records"]),
        ("indexes", before["indexes"]),
    ):
        if backup_copy[label] != expected:
            _fail(f"sqlite .backup copy drifted from the read-only source ({label})")

    # 3. July prerequisites (schema only; the #6 OCR import is separate) and
    #    the repaired August obsolete-field migration, through the existing
    #    library driver so its copy-only guards run unchanged.
    connection = sqlite3.connect(stage_path)
    readiness: list[str] = []
    try:
        missing = set(JULY_PREREQ_TABLES) - table_names(connection)
        if missing:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.commit()
            for sql_path in JULY_MIGRATION_SQLS:
                connection.executescript(sql_path.read_text(encoding="utf-8"))
            connection.execute("PRAGMA foreign_keys = ON")
            connection.commit()
            still_missing = set(JULY_PREREQ_TABLES) - table_names(connection)
            if still_missing:
                _fail(f"July prerequisites still missing after apply: {sorted(still_missing)}")
        _august.migrate(connection, target=stage_path)
        after_fk = connection.execute("PRAGMA foreign_key_check").fetchall()
        if after_fk:
            _fail(f"staged apply left foreign_key_check violations: {after_fk[:5]}")
        # The #6 pinned OCR import runs on this schema after adoption, so the
        # stage must already admit every pinned literal verbatim. Fail closed
        # here instead of letting the import die mid-apply on a CHECK failure.
        readiness = schema_import_readiness(connection)
        if readiness:
            _fail(
                "staged schema is not import-ready for the pinned #6 OCR evidence: "
                + "; ".join(readiness)
            )
    finally:
        connection.close()

    after = snapshot_database(stage_path, removed={}, skip_tables=())
    validation = validate_transition(
        before, after, removed=removed, dropped_tables=dropped
    )

    receipt = {
        "schema": STAGE_RECEIPT_SCHEMA,
        "created_at": utc_now(),
        "label": label,
        "source": {**before["identity"], "sha256": before["sha256"]},
        "stage_path": str(stage_path),
        "stage_sha256": after["sha256"],
        "july_migration_sqls": [str(path) for path in JULY_MIGRATION_SQLS],
        "august_migration": str(_DIR / "2026-08-27_remove_obsolete_fields_sqlite.sql"),
        "ocr_import_applied": False,
        "ocr_import_note": (
            "#6 pinned 5,970-candidate / 1,985-consensus import is a separate "
            "authorized transaction that runs after schema adoption; no OCR rows "
            "are applied during staging"
        ),
        "schema_import_ready": not readiness,
        "schema_import_readiness_problems": readiness,
        "pinned_check_type_literals": list(PINNED_CHECK_TYPE_LITERALS),
        "removed_columns": {table: columns for table, columns in removed.items()},
        "dropped_tables": dropped,
        "before": before,
        "after": after,
        "validation": validation,
    }
    write_json(receipt_dir / "stage-receipt.json", receipt)
    return receipt


# ---------------------------------------------------------------------------
# grants


def _require(mapping: dict[str, Any], key: str, *, what: str = "grants") -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        _fail(f"{what} is missing required field {key!r}")
    return mapping[key]


def load_grants(grants: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(grants, (str, Path)):
        path = Path(grants)
        if not path.exists():
            _fail(f"grants file {path} does not exist")
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = grants
    if not isinstance(data, dict):
        _fail("grants must be a JSON object")
    if data.get("schema") != GRANTS_SCHEMA:
        _fail(f"grants schema {data.get('schema')!r} != {GRANTS_SCHEMA!r}")
    if int(_require(data, "issue_number")) != AUTHORIZED_ISSUE_NUMBER:
        _fail(
            f"grants issue_number must pin the authorized issue #{AUTHORIZED_ISSUE_NUMBER}"
        )
    if int(_require(data, "generation_receipt_issue")) != GENERATION_RECEIPT_ISSUE:
        _fail(
            f"grants generation_receipt_issue must pin #{GENERATION_RECEIPT_ISSUE}"
        )
    _require(data, "authorization")
    for key in (
        "canonical_path",
        "stage_path",
        "stage_receipt",
        "expected_stage_sha256",
        "writer_lease_path",
        "artifact_receipt_dir",
        "backup_timer_unit",
    ):
        _require(data, key)
    source = _require(data, "source")
    for key in ("sha256", "size", "device", "inode", "mtime_ns", "nlink"):
        if key not in source:
            _fail(f"grants.source is missing {key!r}")
    if data.get("backup_timer_paused") is not True:
        _fail(
            "grants.backup_timer_paused must be true: the backup timer is paused "
            "only at the actual captain window, never during preparation"
        )
    return data


def make_grants(
    *,
    canonical: Path | str,
    stage: Path | str,
    stage_receipt: Path | str,
    receipt_dir: Path | str,
    lease_path: Path | str,
    authorization: str,
    source: dict[str, Any] | None = None,
    expected_stage_sha256: str | None = None,
    required_free_bytes: int | None = None,
    backup_timer_unit: str | None = DEFAULT_BACKUP_TIMER_UNIT,
    post_generation_receipt: bool = False,
    generation_receipt_repo: str = GENERATION_RECEIPT_REPO,
) -> dict[str, Any]:
    canonical = Path(canonical)
    stage = Path(stage)
    source = source or {
        **file_identity(canonical),
        "sha256": file_sha256(canonical),
    }
    return {
        "schema": GRANTS_SCHEMA,
        "authorization": authorization,
        "issue_number": AUTHORIZED_ISSUE_NUMBER,
        "generation_receipt_issue": GENERATION_RECEIPT_ISSUE,
        "generation_receipt_repo": generation_receipt_repo,
        "canonical_path": str(canonical.resolve()),
        "stage_path": str(stage.resolve()),
        "stage_receipt": str(Path(stage_receipt).resolve()),
        "expected_stage_sha256": expected_stage_sha256 or file_sha256(stage),
        "source": source,
        "writer_lease_path": str(Path(lease_path).resolve()),
        "artifact_receipt_dir": str(Path(receipt_dir).resolve()),
        "backup_timer_unit": require_backup_timer_unit(backup_timer_unit),
        "backup_timer_paused": True,
        "required_free_bytes": int(
            required_free_bytes if required_free_bytes is not None else DEFAULT_REQUIRED_FREE_BYTES
        ),
        "post_generation_receipt": bool(post_generation_receipt),
    }


def validate_canonical_path(grants: dict[str, Any]) -> Path:
    canonical = Path(grants["canonical_path"]).resolve()
    candidates = [Path(candidate).resolve() for candidate in canonical_candidate_paths()]
    if canonical not in candidates:
        _fail(
            f"canonical_path {canonical} is not one of the configured canonical "
            f"candidates {[str(c) for c in candidates]}; refusing"
        )
    if not canonical.exists():
        _fail(f"canonical_path {canonical} does not exist")
    return canonical


def validate_lease_path(grants: dict[str, Any]) -> Path:
    lease = Path(grants["writer_lease_path"])
    if not lease.is_absolute():
        _fail("writer_lease_path must be absolute")
    resolved = lease.resolve()
    assert_safe_artifact_location(resolved, what="writer lease")
    return resolved


# ---------------------------------------------------------------------------
# process / sidecar / disk / backup gates


def find_open_writers(database: Path, *, exclude_pids: set[int] | None = None) -> list[dict[str, Any]]:
    """Processes holding ``database`` open for write (Linux /proc scan).

    Read-only holders are reported too but do not block: POSIX rename keeps
    their open inode alive, so an old reader is protected rather than killed.
    """
    database = Path(database).resolve()
    exclude = exclude_pids or set()
    target = database.stat()
    identity = (target.st_dev, target.st_ino)
    writers: list[dict[str, Any]] = []
    proc = Path("/proc")
    if not proc.exists():  # pragma: no cover - non-Linux
        return writers
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in exclude:
            continue
        fd_dir = entry / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                if os.stat(fd).st_dev != identity[0] or os.stat(fd).st_ino != identity[1]:
                    continue
                flags = 0
                fdinfo = entry / "fdinfo" / fd.name
                if fdinfo.exists():
                    for line in fdinfo.read_text().splitlines():
                        if line.startswith("flags:"):
                            flags = int(line.split()[1], 8)
                writers.append(
                    {
                        "pid": pid,
                        "fd": fd.name,
                        "command": _proc_command(entry),
                        "write": (flags & 0o3) != 0,
                    }
                )
            except OSError:
                continue
    return writers


def _proc_command(entry: Path) -> str:
    try:
        return (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode(
            "utf-8", "replace"
        ).strip()
    except OSError:  # pragma: no cover - defensive
        return ""


def assert_no_write_holders(database: Path) -> list[dict[str, Any]]:
    holders = find_open_writers(database, exclude_pids={os.getpid()})
    writers = [holder for holder in holders if holder["write"]]
    if writers:
        _fail(
            f"refusing: processes hold {database.name} open for write: "
            f"{writers[:5]}; canonical is single-writer local disk only"
        )
    return holders


def assert_no_sidecars(database: Path) -> None:
    sidecars = [
        Path(str(database) + suffix)
        for suffix in ("-wal", "-shm", "-journal")
        if Path(str(database) + suffix).exists()
    ]
    if sidecars:
        _fail(
            f"refusing: SQLite sidecar files exist beside {database.name}: "
            f"{[path.name for path in sidecars]}; a journal/WAL replay against a "
            "replaced file would strand committed writes"
        )


def running_backup_processes() -> list[int]:
    pids: list[int] = []
    proc = Path("/proc")
    if not proc.exists():  # pragma: no cover - non-Linux
        return pids
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        cmdline = _proc_command(entry)
        if "backup_foipop_corpus.py" in cmdline and "pgrep" not in cmdline:
            pids.append(int(entry.name))
    return pids


def assert_backup_quiesced(grants: dict[str, Any]) -> None:
    running = running_backup_processes()
    if running:
        _fail(
            f"refusing: backup timer job still running (pids {running}); the "
            f"captain pauses {grants['backup_timer_unit']} at the window start, "
            "and no routine large backup overlaps the adopt"
        )


def systemd_user_unit_state(unit: str) -> str:
    """Actual ``systemctl --user is-active`` state for ``unit``.

    The grants ``backup_timer_paused`` field is the operator's assertion; this
    reads the live unit state so a still-active timer cannot ride the assertion
    (review B3). A missing unit reports ``inactive``; a missing ``systemctl``
    fails closed rather than passing on an unverifiable assertion.
    """
    try:
        completed = subprocess.run(
            [SYSTEMCTL_BIN, "--user", "is-active", unit],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:  # pragma: no cover - host without systemctl
        _fail(f"refusing: cannot query {SYSTEMCTL_BIN} --user is-active {unit}: {exc}")
    text = (completed.stdout or "").strip() or (completed.stderr or "").strip()
    return text.splitlines()[-1].strip() if text else "unknown"


def require_backup_timer_unit(unit: Any) -> str:
    """An unnamed or unknown timer reads ``inactive``, which would skip the gate: refuse instead."""
    if not unit:
        _fail("refusing: no backup timer unit; set FOIPOP_BACKUP_TIMER_UNIT or pass --backup-timer-unit")
    try:
        load = subprocess.run([SYSTEMCTL_BIN, "--user", "show", "--property=LoadState", "--value", str(unit)],
                              capture_output=True, text=True, check=False).stdout.strip()
    except OSError as exc:  # pragma: no cover - host without systemctl
        _fail(f"refusing: cannot query {SYSTEMCTL_BIN} --user show {unit}: {exc}")
    if load in ("", "not-found"):
        _fail(f"refusing: systemd does not know the backup timer unit {unit} (LoadState={load or 'unreadable'})")
    return str(unit)


def assert_backup_timer_inactive(grants: dict[str, Any]) -> dict[str, Any]:
    """Refuse unless the backup timer's *actual* state is not active."""
    unit = require_backup_timer_unit(grants.get("backup_timer_unit") or DEFAULT_BACKUP_TIMER_UNIT)
    state = systemd_user_unit_state(unit)
    if state in TIMER_ACTIVE_STATES:
        _fail(
            f"refusing: {unit} is actually {state!r} per `{SYSTEMCTL_BIN} --user "
            "is-active`; grants.backup_timer_paused is only an assertion. Pause "
            "the timer at the captain window before adopting, or its scheduled "
            "backup can consume the reserved disk the floor assumed"
        )
    return {
        "unit": unit,
        "state": state,
        "checked_at": utc_now(),
        "source": f"{SYSTEMCTL_BIN} --user is-active",
    }


def required_disk_floor(*, reserve_bytes: int, canonical_bytes: int) -> int:
    """Reserve plus the actual adopt working set (fresh rollback + stage temp).

    A documented, conservative reserve for other writers, retained rollback
    images and filesystem slack, plus ``WORKING_SET_DB_COPIES`` copies of the
    canonical database: the fresh byte rollback image and the same-directory
    temp copy of the stage. The reviewed stage itself already exists on disk
    when this floor is checked, so it is not counted again here.
    """
    return int(reserve_bytes) + WORKING_SET_DB_COPIES * int(canonical_bytes)


def assert_disk_headroom(grants: dict[str, Any], *, canonical: Path, stage: Path, receipt_dir: Path) -> None:
    reserve = int(grants.get("required_free_bytes") or DEFAULT_REQUIRED_FREE_BYTES)
    canonical_bytes = canonical.stat().st_size
    working_set = WORKING_SET_DB_COPIES * canonical_bytes
    floor = required_disk_floor(reserve_bytes=reserve, canonical_bytes=canonical_bytes)
    for path in (canonical.parent, stage.parent, receipt_dir):
        usage = shutil.disk_usage(path)
        if usage.free < floor:
            _fail(
                f"refusing: {path} has {usage.free} free bytes, below the reserved "
                f"floor {floor} (reserve {reserve} + working set {working_set} = "
                f"{WORKING_SET_DB_COPIES} x {canonical_bytes} bytes)"
            )


# ---------------------------------------------------------------------------
# writer lease and fence


class WriterLease:
    """Exclusive local file lock pinning single-writer custody for the window."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._handle = None

    def __enter__(self) -> "WriterLease":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+")
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._handle.close()
            self._handle = None
            raise AdoptionRefused(
                f"refusing: writer lease {self.path} is held by another process "
                f"({exc}); canonical already has a writer"
            ) from exc
        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write(
            json.dumps(
                {"pid": os.getpid(), "acquired_at": utc_now(), "path": str(self.path)},
                sort_keys=True,
            )
        )
        self._handle.flush()
        os.fsync(self._handle.fileno())
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._handle is not None:
            try:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            finally:
                self._handle.close()
                self._handle = None


class WriterFence:
    """SQLite ``BEGIN IMMEDIATE`` held across the replacement."""

    def __init__(self, database: Path):
        self.database = Path(database)
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> "WriterFence":
        self.connection = sqlite3.connect(self.database, timeout=0.25, isolation_level=None)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            self.connection.close()
            self.connection = None
            raise AdoptionRefused(
                f"refusing: writer fence failed, {self.database.name} is locked by "
                f"another writer ({exc})"
            ) from exc
        return self

    def __exit__(self, exc_type: Any, *exc: Any) -> None:
        if self.connection is not None:
            try:
                self.connection.execute("ROLLBACK")
            except sqlite3.Error:  # pragma: no cover - swapped-away inode may be busy
                pass
            self.connection.close()
            self.connection = None


# ---------------------------------------------------------------------------
# adoption


def validate_stage_against(
    *,
    stage: Path,
    stage_receipt: dict[str, Any],
    source_snapshot: dict[str, Any],
    canonical_sha256: str,
) -> dict[str, Any]:
    """Re-prove the reviewed stage against the fresh rollback snapshot."""
    if stage_receipt.get("schema") != STAGE_RECEIPT_SCHEMA:
        _fail(f"stage receipt schema {stage_receipt.get('schema')!r} is not recognized")
    actual_stage_sha = file_sha256(stage)
    if actual_stage_sha != stage_receipt.get("stage_sha256"):
        _fail("stage file digest does not match its receipt (stale or tampered stage)")
    if Path(stage_receipt["stage_path"]).resolve() != stage.resolve():
        _fail("stage receipt names a different stage path")
    if stage_receipt.get("schema_import_ready") is not True:
        _fail(
            "reviewed stage receipt does not assert schema import readiness: "
            f"{stage_receipt.get('schema_import_readiness_problems')!r}"
        )

    removed = {k: list(v) for k, v in stage_receipt["removed_columns"].items()}
    current_stage = snapshot_database(stage, removed={}, skip_tables=())
    probe = connect_ro(stage)
    try:
        live_readiness = schema_import_readiness(probe)
        stage_index_preimages = index_preimage_definitions(probe)
    finally:
        probe.close()
    if live_readiness:
        _fail(
            "stage schema no longer admits the pinned #6 OCR literals: "
            + "; ".join(live_readiness)
        )
    # B1 re-check: the stage in hand must still carry the wide definition of
    # every intended narrowing, so the proof cannot be satisfied by a receipt
    # whose transition claim is stale or hand-written.
    wide_index_proofs = verify_narrowed_index_preimages(
        stage_receipt["before"]["indexes"], stage_index_preimages
    )
    if current_stage["logical_records"] != stage_receipt["after"]["logical_records"]:
        _fail("stage logical records drifted from the reviewed stage receipt")
    expected_counts = stage_receipt["after"]["counts"]
    for table, count in expected_counts.items():
        if current_stage["counts"].get(table) != count:
            _fail(f"stage record count drifted for {table}: {count} -> {current_stage['counts'].get(table)}")

    # The canonical *file* must still be the staging source, and the fresh
    # rollback copy must reproduce the staging source logically. The rollback
    # is a .backup copy, so byte identity is not claimed; logical equality is.
    if canonical_sha256 != stage_receipt["source"]["sha256"]:
        _fail(
            "canonical changed since the stage was built: canonical sha256 "
            f"{canonical_sha256} != staging source "
            f"{stage_receipt['source']['sha256']}; rebuild and re-review the stage"
        )
    before = stage_receipt["before"]
    for table, record in before["logical_records"].items():
        if source_snapshot["logical_records"].get(table) != record:
            _fail(f"canonical logical records drifted since staging for {table}")
    for key, histogram in before["warnings"].items():
        if source_snapshot["warnings"].get(key) != histogram:
            _fail(f"canonical warning distribution drifted since staging for {key}")
    for table, count in before["counts"].items():
        if source_snapshot["counts"].get(table) != count:
            _fail(f"canonical record count drifted since staging for {table}")
    return {
        "stage_sha256": actual_stage_sha,
        "stage_records": len(current_stage["logical_records"]),
        "source_unchanged_since_stage": True,
        "warnings_unchanged_since_stage": sorted(before["warnings"].keys()),
        "wide_index_preimages": wide_index_proofs,
    }


def _take_fresh_rollback(
    *,
    canonical: Path,
    receipt_dir: Path,
    expected_snapshot: dict[str, Any],
) -> dict[str, Any]:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    rollback_dir = receipt_dir / "rollback" / stamp
    rollback_dir.mkdir(parents=True, exist_ok=True)
    rollback_path = rollback_dir / f"{canonical.name}.pre-adoption-{stamp}.sqlite"
    if rollback_path.exists():
        _fail(f"rollback image {rollback_path} already exists; refusing to overwrite")
    try:
        # Raw byte copy under the held writer fence: reading does not change the
        # file, RESERVED blocks every other writer, and exact bytes let restore
        # return the original generation, not merely a logical equivalent.
        shutil.copyfile(canonical, rollback_path)
        with open(rollback_path, "rb+") as handle:
            os.fsync(handle.fileno())
    except BaseException:
        rollback_path.unlink(missing_ok=True)
        raise
    rollback_sha = file_sha256(rollback_path)
    connection = connect_ro(rollback_path)
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        fk = [list(row) for row in connection.execute("PRAGMA foreign_key_check")]
    finally:
        connection.close()
    if integrity != "ok" or fk:
        _fail(f"fresh rollback image failed verification: {integrity} / {fk[:3]}")
    if rollback_sha != expected_snapshot["sha256"]:
        _fail(
            "fresh rollback image bytes differ from the pinned canonical source; "
            "canonical changed during the copy"
        )
    record = {
        "path": str(rollback_path),
        "sha256": rollback_sha,
        "size": rollback_path.stat().st_size,
        "created_at": utc_now(),
        "integrity_check": integrity,
        "foreign_key_check": fk,
        "is_original_canonical_bytes": True,
    }
    write_json(rollback_dir / "rollback-receipt.json", record)
    return record


IDENTITY_KEYS = ("path", "size", "device", "inode", "mtime_ns", "nlink")


def _identity_subset(identity: dict[str, Any]) -> dict[str, Any]:
    return {key: identity[key] for key in IDENTITY_KEYS}


def _write_pre_swap_intent(
    *,
    canonical: Path,
    stage: Path,
    rollback: dict[str, Any],
    pre_swap: dict[str, Any],
    post_swap_sha256: str,
    authorization: str,
    issue_number: int,
) -> dict[str, Any]:
    """Persist the pre-swap intent + rollback identity before the replace.

    If the swap succeeds but the adoption receipt never finalizes (crash,
    failing post-swap verification, un-writable receipt dir), this durable
    record is what lets ``restore_original`` recover the original bytes instead
    of refusing with "no adoption receipt". It is written once, fsynced, and
    never overwritten.
    """
    rollback_path = Path(rollback["path"])
    intent_path = rollback_path.parent / "pre-swap-intent.json"
    if intent_path.exists():
        _fail(f"pre-swap intent {intent_path} already exists; refusing to overwrite")
    payload = {
        "schema": PRE_SWAP_INTENT_SCHEMA,
        "created_at": utc_now(),
        "authorization": authorization,
        "issue_number": issue_number,
        "canonical_path": str(canonical),
        "stage_path": str(stage),
        "pre_swap": {**_identity_subset(pre_swap), "sha256": pre_swap["sha256"]},
        "post_swap_sha256": post_swap_sha256,
        "rollback_image": {
            "path": str(rollback_path),
            "sha256": rollback["sha256"],
            "size": rollback["size"],
        },
        "intent": (
            "replace canonical with the reviewed stage via os.replace; if the "
            "adoption receipt is not finalized, restore_original recovers from "
            "this intent plus rollback_image"
        ),
        "cooperative_writer_note": COOPERATIVE_WRITER_NOTE,
    }
    write_json(intent_path, payload)
    return {**payload, "path": str(intent_path)}


def _adopt_stage_file(*, canonical: Path, stage: Path, expected_identity: dict[str, Any]) -> dict[str, Any]:
    temp = canonical.parent / f".{canonical.name}.adopt-{os.getpid()}.tmp"
    if temp.exists():
        _fail(f"adoption temp file {temp} already exists; refusing")
    try:
        shutil.copyfile(stage, temp)
        with open(temp, "rb+") as handle:
            os.fsync(handle.fileno())
        if file_identity(canonical) != _identity_subset(expected_identity):
            _fail("canonical changed between validation and replacement; refusing")
        os.replace(temp, canonical)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    with open(canonical, "rb+") as handle:
        os.fsync(handle.fileno())
    dir_fd = os.open(canonical.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return {"temp": str(temp), "replaced_at": utc_now()}


def adopt_canonical(
    grants: dict[str, Any] | str | Path,
) -> dict[str, Any]:
    data = load_grants(grants)
    canonical = validate_canonical_path(data)
    stage = Path(data["stage_path"]).resolve()
    stage_receipt_path = Path(data["stage_receipt"]).resolve()
    receipt_dir = Path(data["artifact_receipt_dir"]).resolve()
    lease_path = validate_lease_path(data)

    assert_safe_target(stage)
    assert_safe_artifact_location(receipt_dir)
    assert_local_path(canonical, what="canonical database")
    if stage == canonical:
        _fail("stage path resolves to the canonical database")

    pinned = dict(data["source"])
    current = {**file_identity(canonical), "sha256": None}
    for key in ("size", "device", "inode", "mtime_ns", "nlink"):
        if int(pinned[key]) != int(current[key]):
            _fail(
                f"canonical {key} drifted from the grants pin "
                f"({pinned[key]} -> {current[key]}); re-pin at the window"
            )
    current_sha = file_sha256(canonical)
    if current_sha != pinned["sha256"]:
        _fail(
            "canonical sha256 drifted from the grants pin "
            f"({pinned['sha256']} -> {current_sha}); re-pin at the window"
        )
    current["sha256"] = current_sha

    if file_sha256(stage) != data["expected_stage_sha256"]:
        _fail("stage digest does not match grants.expected_stage_sha256 (stale stage)")
    if not stage_receipt_path.exists():
        _fail(f"stage receipt {stage_receipt_path} is missing; nothing reviewed to adopt")
    stage_receipt = json.loads(stage_receipt_path.read_text(encoding="utf-8"))

    assert_backup_quiesced(data)
    outer_timer = assert_backup_timer_inactive(data)
    assert_no_sidecars(canonical)
    assert_no_write_holders(canonical)
    assert_disk_headroom(data, canonical=canonical, stage=stage, receipt_dir=receipt_dir)

    with WriterLease(lease_path):
        with WriterFence(canonical):
            # B3: the outer gates can go stale in the interval before the swap.
            # Repeat the writer/sidecar/backup/timer/disk checks inside the
            # fence, immediately before the rollback copy and the replace; the
            # timer's actual state is the one that consumes reserved disk.
            fence_report = assert_no_write_holders(canonical)
            assert_no_sidecars(canonical)
            assert_backup_quiesced(data)
            fence_timer = assert_backup_timer_inactive(data)
            assert_disk_headroom(data, canonical=canonical, stage=stage, receipt_dir=receipt_dir)
            if file_identity(canonical) != _identity_subset(current):
                _fail("canonical changed inside the writer fence; refusing")
            rollback = _take_fresh_rollback(
                canonical=canonical,
                receipt_dir=receipt_dir,
                expected_snapshot=current,
            )
            rollback_snapshot = snapshot_database(
                Path(rollback["path"]),
                removed={
                    table: columns
                    for table, columns in stage_receipt["removed_columns"].items()
                    if table not in set(stage_receipt["dropped_tables"])
                },
                skip_tables=stage_receipt["dropped_tables"],
                hash_file=False,
            )
            validation = validate_stage_against(
                stage=stage,
                stage_receipt=stage_receipt,
                source_snapshot=rollback_snapshot,
                canonical_sha256=current_sha,
            )
            # Durable pre-swap record: written and fsynced before os.replace, so
            # a swap that succeeds without a finalized adoption receipt is still
            # recoverable by restore_original.
            intent = _write_pre_swap_intent(
                canonical=canonical,
                stage=stage,
                rollback=rollback,
                pre_swap=current,
                post_swap_sha256=stage_receipt["stage_sha256"],
                authorization=data["authorization"],
                issue_number=data["issue_number"],
            )
            replacement = _adopt_stage_file(
                canonical=canonical, stage=stage, expected_identity=current
            )

    adopted = snapshot_database(canonical, removed={}, skip_tables=())
    if adopted["integrity_check"] != "ok" or adopted["foreign_key_check"]:
        _fail(
            f"adopted canonical failed verification: {adopted['integrity_check']} / "
            f"{adopted['foreign_key_check'][:3]}"
        )
    if adopted["sha256"] != stage_receipt["stage_sha256"]:
        _fail("adopted canonical digest does not equal the reviewed stage digest")

    receipt = {
        "schema": ADOPTION_RECEIPT_SCHEMA,
        "adopted_at": utc_now(),
        "authorization": data["authorization"],
        "issue_number": data["issue_number"],
        "canonical_path": str(canonical),
        "source_identity": pinned,
        "stage_path": str(stage),
        "stage_sha256": stage_receipt["stage_sha256"],
        "adopted_sha256": adopted["sha256"],
        "rollback_image": rollback,
        "pre_swap_intent": {
            "path": intent["path"],
            "created_at": intent["created_at"],
            "post_swap_sha256": intent["post_swap_sha256"],
        },
        "replacement": replacement,
        "stage_validation": validation,
        "writer_lease_path": str(lease_path),
        "writer_fence": "BEGIN IMMEDIATE held across the replacement",
        "process_fence": fence_report,
        "sidecars_absent": True,
        "backup_timer_unit": data["backup_timer_unit"],
        "backup_timer_paused": True,
        "backup_timer_assertion": "grants.backup_timer_paused is an operator assertion, not a check",
        "backup_timer_check_outer": outer_timer,
        "backup_timer_check_in_fence": fence_timer,
        "cooperative_writer_note": COOPERATIVE_WRITER_NOTE,
        "old_readers_protected_note": (
            "readers holding the prior inode keep reading it after the atomic "
            "rename; the original bytes are retained as the dated rollback image"
        ),
        "generation_receipt_issue": data["generation_receipt_issue"],
        "ocr_import_applied": False,
        "status": "adopted",
    }
    write_json(receipt_dir / "adoption-receipt.json", receipt)
    generation = build_generation_receipt(
        receipt=receipt,
        stage_receipt=stage_receipt,
        grants=data,
    )
    write_json(receipt_dir / "generation-receipt.json", generation)
    if data.get("post_generation_receipt"):
        post_generation_receipt(data, receipt_dir / "generation-receipt.json")
    return receipt


def build_generation_receipt(
    *,
    receipt: dict[str, Any],
    stage_receipt: dict[str, Any],
    grants: dict[str, Any],
) -> dict[str, Any]:
    """The maintenance-start + schema-generation receipt for issue #24.

    The corpus census must bind a stable generation; this is the record that
    says which canonical generation the schema adoption produced.
    """
    return {
        "schema": GENERATION_RECEIPT_SCHEMA,
        "created_at": utc_now(),
        "issue_number": grants["generation_receipt_issue"],
        "repository": grants.get("generation_receipt_repo", GENERATION_RECEIPT_REPO),
        "authorization": grants["authorization"],
        "maintenance_window": {
            "started": stage_receipt.get("created_at"),
            "adopted": receipt["adopted_at"],
        },
        "canonical_path": receipt["canonical_path"],
        "generation": {
            "pre_adoption_sha256": receipt["source_identity"]["sha256"],
            "post_adoption_sha256": receipt["adopted_sha256"],
            "schema_markers": stage_receipt["after"]["schema_markers"],
            "table_count_before": stage_receipt["before"]["table_count"],
            "table_count_after": stage_receipt["after"]["table_count"],
        },
        "removed_columns": stage_receipt["removed_columns"],
        "dropped_tables": stage_receipt["dropped_tables"],
        "preimage_counts": {
            "column_specs": len(stage_receipt["validation"]["removed_columns"]),
            "value_rows": stage_receipt["validation"].get("removed_column_preimage_rows"),
        },
        "rollback_image_sha256": receipt["rollback_image"]["sha256"],
        "ocr_import_applied": False,
        "restore_command": (
            "python ns-government-watch/schema/migrations/canonical_staged_adoption.py "
            "restore --grants <grants.json>"
        ),
    }


def post_generation_receipt(grants: dict[str, Any], receipt_path: Path) -> None:
    repo = grants.get("generation_receipt_repo", GENERATION_RECEIPT_REPO)
    issue = str(grants["generation_receipt_issue"])
    subprocess.run(
        ["gh", "issue", "comment", issue, "--repo", repo, "--body-file", str(receipt_path)],
        check=True,
    )


# ---------------------------------------------------------------------------
# restore


def _recovery_from_adoption(canonical: Path, adoption: dict[str, Any]) -> dict[str, Any]:
    if Path(str(adoption.get("canonical_path", ""))).resolve() != canonical:
        _fail("adoption receipt names a different canonical path; refusing to restore")
    rollback = adoption.get("rollback_image") or {}
    for key in ("path", "sha256"):
        if not rollback.get(key):
            _fail(f"adoption receipt is missing rollback_image.{key}")
    pre = (adoption.get("source_identity") or {}).get("sha256")
    post = adoption.get("adopted_sha256")
    if not pre or not post:
        _fail("adoption receipt is missing the pre/post adoption sha256")
    return {
        "source": "adoption-receipt.json",
        "canonical_path": adoption["canonical_path"],
        "rollback_path": rollback["path"],
        "rollback_sha256": rollback["sha256"],
        "pre_swap_sha256": pre,
        "post_swap_sha256": post,
    }


def _recovery_from_pre_swap_intent(
    canonical: Path,
    receipt_dir: Path,
) -> dict[str, Any] | None:
    """Find a durable pre-swap intent matching the current canonical bytes.

    Used when the swap happened but ``adoption-receipt.json`` never finalized.
    Returns ``None`` when no recorded intent matches the file in hand, which the
    caller turns into a refusal rather than a clobber.
    """
    rollback_root = receipt_dir / "rollback"
    if not rollback_root.is_dir():
        return None
    current_sha = file_sha256(canonical) if canonical.exists() else None
    candidates: list[tuple[str, Path, dict[str, Any]]] = []
    for intent_path in rollback_root.glob("*/pre-swap-intent.json"):
        try:
            payload = json.loads(intent_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("schema") != PRE_SWAP_INTENT_SCHEMA:
            continue
        try:
            intent_canonical = Path(str(payload["canonical_path"])).resolve()
        except (KeyError, TypeError):
            continue
        if intent_canonical != canonical:
            continue
        candidates.append((intent_path.parent.name, intent_path, payload))
    for _stamp, intent_path, payload in sorted(
        candidates, reverse=True, key=lambda item: item[0]
    ):
        if payload.get("post_swap_sha256") != current_sha:
            continue
        rollback_image = payload.get("rollback_image") or {}
        pre_swap = payload.get("pre_swap") or {}
        for key in ("path", "sha256"):
            if not rollback_image.get(key):
                _fail(f"pre-swap intent {intent_path} is missing rollback_image.{key}")
        if not pre_swap.get("sha256"):
            _fail(f"pre-swap intent {intent_path} is missing pre_swap.sha256")
        return {
            "source": str(intent_path),
            "canonical_path": payload["canonical_path"],
            "rollback_path": rollback_image["path"],
            "rollback_sha256": rollback_image["sha256"],
            "pre_swap_sha256": pre_swap["sha256"],
            "post_swap_sha256": payload["post_swap_sha256"],
        }
    return None


def restore_original(grants: dict[str, Any] | str | Path) -> dict[str, Any]:
    """Restore canonical from the retained rollback image, under the same gates.

    Recovery works from the finalized adoption receipt when it exists, and from
    the durable pre-swap intent otherwise, so a swap that happened without a
    finalized receipt is still reversible. A rollback image whose digest is not
    the recorded pre-swap original, or a canonical that does not match the
    recorded post-swap generation, refuses instead of clobbering.
    """
    data = load_grants(grants)
    canonical = validate_canonical_path(data)
    receipt_dir = Path(data["artifact_receipt_dir"]).resolve()
    lease_path = validate_lease_path(data)
    adoption_receipt_path = receipt_dir / "adoption-receipt.json"
    if adoption_receipt_path.exists():
        adoption = json.loads(adoption_receipt_path.read_text(encoding="utf-8"))
        recovery = _recovery_from_adoption(canonical, adoption)
    else:
        recovery = _recovery_from_pre_swap_intent(canonical, receipt_dir)
        if recovery is None:
            _fail(
                f"no adoption receipt at {adoption_receipt_path} and canonical does "
                "not match any durable pre-swap intent; the swap is either absent "
                "or from an unrelated generation, so nothing is recoverable"
            )

    rollback_path = Path(recovery["rollback_path"])
    if not rollback_path.exists():
        _fail(f"rollback image {rollback_path} is missing; restore from the dated backup instead")
    if file_sha256(rollback_path) != recovery["rollback_sha256"]:
        _fail("rollback image digest drift; refusing to restore a tampered snapshot")
    if recovery["rollback_sha256"] != recovery["pre_swap_sha256"]:
        _fail(
            "rollback image is not the pre-swap original bytes recorded in "
            f"{recovery['source']}; refusing to restore a mismatched snapshot"
        )

    assert_backup_quiesced(data)
    assert_backup_timer_inactive(data)
    assert_no_sidecars(canonical)
    assert_no_write_holders(canonical)
    current = {**file_identity(canonical), "sha256": file_sha256(canonical)}
    if current["sha256"] != recovery["post_swap_sha256"]:
        _fail(
            "canonical does not match the adopted generation; refusing to clobber "
            "an unrelated state"
        )

    with WriterLease(lease_path):
        with WriterFence(canonical):
            assert_no_write_holders(canonical)
            assert_no_sidecars(canonical)
            assert_backup_quiesced(data)
            assert_backup_timer_inactive(data)
            if file_identity(canonical) != _identity_subset(current):
                _fail("canonical changed inside the writer fence; refusing")
            temp = canonical.parent / f".{canonical.name}.restore-{os.getpid()}.tmp"
            if temp.exists():
                _fail(f"restore temp file {temp} already exists; refusing")
            try:
                shutil.copyfile(rollback_path, temp)
                with open(temp, "rb+") as handle:
                    os.fsync(handle.fileno())
                os.replace(temp, canonical)
            except BaseException:
                temp.unlink(missing_ok=True)
                raise
            fsync_directory(canonical.parent)

    restored = snapshot_database(canonical, removed={}, skip_tables=())
    if restored["sha256"] != recovery["pre_swap_sha256"]:
        _fail("restored canonical digest does not equal the retained original")
    receipt = {
        "schema": RESTORE_RECEIPT_SCHEMA,
        "restored_at": utc_now(),
        "canonical_path": str(canonical),
        "restored_from": str(rollback_path),
        "recovery_source": recovery["source"],
        "restored_sha256": restored["sha256"],
        "original_sha256": recovery["pre_swap_sha256"],
        "adopted_sha256": recovery["post_swap_sha256"],
        "writer_fence": "BEGIN IMMEDIATE held across the replacement",
        "status": "restored",
    }
    write_json(receipt_dir / "restore-receipt.json", receipt)
    return receipt


# ---------------------------------------------------------------------------
# CLI


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Guarded canonical SQLite staged adoption for the #13 migration lane. "
            "There is deliberately no production/force flag; only an exact grants "
            "JSON unlocks a canonical write."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    stage = sub.add_parser(
        "stage",
        help="build + validate a read-only staged copy (canonical is never written)",
    )
    stage.add_argument("--source", type=Path, required=True)
    stage.add_argument("--stage", type=Path, required=True)
    stage.add_argument("--receipt-dir", type=Path, required=True)
    stage.add_argument("--label", default="canonical")

    grants = sub.add_parser("grants", help="write an exact grants JSON pin")
    grants.add_argument("--canonical", type=Path, required=True)
    grants.add_argument("--stage", type=Path, required=True)
    grants.add_argument("--stage-receipt", type=Path, required=True)
    grants.add_argument("--receipt-dir", type=Path, required=True)
    grants.add_argument("--lease", type=Path, required=True)
    grants.add_argument("--authorization", required=True)
    grants.add_argument("--out", type=Path, required=True)
    grants.add_argument("--required-free-bytes", type=int, default=None)
    grants.add_argument("--backup-timer-unit", default=DEFAULT_BACKUP_TIMER_UNIT)
    grants.add_argument("--post-generation-receipt", action="store_true")
    grants.add_argument("--generation-receipt-repo", default=GENERATION_RECEIPT_REPO)

    adopt = sub.add_parser("adopt", help="adopt a reviewed stage onto canonical")
    adopt.add_argument("--grants", type=Path, required=True)

    restore = sub.add_parser("restore", help="restore canonical from the retained rollback image")
    restore.add_argument("--grants", type=Path, required=True)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "stage":
        receipt = build_stage(
            source=args.source,
            stage_path=args.stage,
            receipt_dir=args.receipt_dir,
            label=args.label,
        )
        print(canonical_json({
            "status": "staged",
            "stage_path": receipt["stage_path"],
            "stage_sha256": receipt["stage_sha256"],
            "validation_passed": receipt["validation"]["passed"],
        }))
        return 0
    if args.command == "grants":
        payload = make_grants(
            canonical=args.canonical,
            stage=args.stage,
            stage_receipt=args.stage_receipt,
            receipt_dir=args.receipt_dir,
            lease_path=args.lease,
            authorization=args.authorization,
            required_free_bytes=args.required_free_bytes,
            backup_timer_unit=args.backup_timer_unit,
            post_generation_receipt=args.post_generation_receipt,
            generation_receipt_repo=args.generation_receipt_repo,
        )
        assert_safe_artifact_location(args.out, what="grants file")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(canonical_json({"status": "grants-written", "out": str(args.out)}))
        return 0
    if args.command == "adopt":
        receipt = adopt_canonical(args.grants)
        print(canonical_json({"status": "adopted", "adopted_sha256": receipt["adopted_sha256"]}))
        return 0
    if args.command == "restore":
        receipt = restore_original(args.grants)
        print(canonical_json({"status": "restored", "restored_sha256": receipt["restored_sha256"]}))
        return 0
    raise SystemExit(f"unknown command {args.command!r}")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
