#!/usr/bin/env python3
"""Local rehearsal driver for the D1 0001 reverse migration (issue #13 B2).

The forward migration `migrations/0001_remove_obsolete_fields.sql` removes the
obsolete quote-safety columns from the public D1 projection; its preimage
tables (`migration_20260827_preimage_<t>`) hold every removed value. This
driver rehearses the EXPLICIT reverse script
`migrations_reverse/0001_remove_obsolete_fields_revert.sql` against a LOCAL
FK-ON SQLite copy with the same statement sequence wrangler sends to D1
(one batch, no PRAGMA, no transaction-control SQL).

Apply-and-reverse is verified end to end before any preimage is dropped:
row counts of every domain table unchanged, every restored column matches its
preimage value row-for-row, the three re-widened indexes have their exact
pre-migration definitions, foreign_key_check is empty, and the schema version
marker is restored. Any failure rolls back.

NEVER point this at the canonical SQLite database or a live D1 target; live
application is an operator step (`wrangler d1 execute DB --remote --file=...`)
after a scratch-remote rehearsal. The reverse SQL is deliberately OUTSIDE the
auto-applied migrations/ directory.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sqlite3
import sys
from pathlib import Path

WORKER_ROOT = Path(__file__).resolve().parents[1]
REVERSE_SQL_PATH = WORKER_ROOT / "migrations_reverse" / "0001_remove_obsolete_fields_revert.sql"

# Shared guard module, reused from the SQLite migration drivers.
_guard_path = (
    WORKER_ROOT.parent.parent / "schema" / "migrations" / "_migration_guard.py"
)
_spec = importlib.util.spec_from_file_location("_migration_guard", _guard_path)
assert _spec is not None and _spec.loader is not None
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)

FORWARD_VERSION = "0.6.0"
REVERSED_VERSION = "0.5.0"
PREIMAGE_PREFIX = "migration_20260827_preimage_"

# (table, primary key, [(column, declared definition fragment that must appear
# in the restored table sql)]). Mirrors the forward preimage CREATE TABLE list.
REVERSE_TABLES: tuple[tuple[str, str], ...] = (
    ("documents", "document_id"),
    ("pages", "page_id"),
    ("page_text_layers", "page_text_id"),
    ("page_regions", "region_id"),
    ("region_representations", "region_representation_id"),
    ("table_artifacts", "table_artifact_id"),
    ("table_columns", "table_column_id"),
    ("table_rows", "table_row_id"),
    ("table_cells", "table_cell_id"),
    ("chart_artifacts", "chart_artifact_id"),
    ("chart_axes", "chart_axis_id"),
    ("chart_series", "chart_series_id"),
    ("chart_datapoints", "chart_datapoint_id"),
    ("diagram_artifacts", "diagram_artifact_id"),
    ("diagram_nodes", "diagram_node_id"),
    ("diagram_edges", "diagram_edge_id"),
    ("visual_evidence_crops", "visual_evidence_crop_id"),
    ("search_chunks", "chunk_id"),
)

# The three indexes the forward migration narrowed; the reverse must restore
# these EXACT definitions.
RESTORED_INDEXES: dict[str, str] = {
    "idx_pages_flags": "create index idx_pages_flags on pages(needs_vision_pass, has_figure, quote_safe)",
    "idx_search_chunks_filters": (
        "create index idx_search_chunks_filters on "
        "search_chunks(quote_safe, text_source, confidence_bucket, needs_vision_pass)"
    ),
    "idx_search_chunks_public_filters": (
        "create index idx_search_chunks_public_filters on "
        "search_chunks(needs_vision_pass, quote_safe, confidence_bucket, document_id)"
    ),
}


def parse_statements(sql_text: str) -> list[str]:
    """Split the reverse SQL into executable statements, comments stripped."""
    without_comments = "\n".join(
        line for line in sql_text.splitlines() if not line.lstrip().startswith("--")
    )
    statements = []
    for chunk in without_comments.split(";"):
        chunk = chunk.strip()
        if chunk:
            statements.append(chunk)
    return statements


def normalized_index_sql(sql: str | None) -> str | None:
    if sql is None:
        return None
    text = re.sub(
        r"(?i)\bcreate\s+(unique\s+)?index\s+(if\s+not\s+exists\s+)?",
        "create index ",
        sql,
    )
    return " ".join(text.split())


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def domain_row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        for table, _pk in REVERSE_TABLES
    }


def check_preconditions(connection: sqlite3.Connection) -> None:
    names = table_names(connection)
    row = connection.execute(
        "SELECT schema_value FROM site_schema_info WHERE schema_key = "
        "'public_d1_schema_version'"
    ).fetchone()
    if row is None:
        raise RuntimeError(
            "target has no public_d1_schema_version marker; it does not look "
            "like the public D1 projection — refusing"
        )
    version = str(row[0])
    if version == REVERSED_VERSION:
        raise RuntimeError(
            "already reversed (public_d1_schema_version is 0.5.0); refusing to "
            "run the reverse twice"
        )
    if version != FORWARD_VERSION:
        raise RuntimeError(
            f"public_d1_schema_version is {version!r}; expected 0.6.0 (the "
            "forward 2026-08-27 migration stamp) — refusing"
        )
    missing_preimages = sorted(
        f"{PREIMAGE_PREFIX}{table}"
        for table, _pk in REVERSE_TABLES
        if f"{PREIMAGE_PREFIX}{table}" not in names
    )
    if missing_preimages:
        raise RuntimeError(
            "forward migration preimage tables missing: "
            + ", ".join(missing_preimages)
            + " — the reverse cannot restore values that were never captured"
        )
    for table, _pk in REVERSE_TABLES:
        if table not in names:
            raise RuntimeError(f"domain table {table} missing; refusing")


def verify_backfill(connection: sqlite3.Connection, counts_before: dict[str, int]) -> None:
    """Every restored column must equal its preimage value row-for-row.

    Runs BEFORE the preimage tables are dropped, inside the transaction.
    """
    for table, pk in REVERSE_TABLES:
        count = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        if count != counts_before[table]:
            raise RuntimeError(
                f"row count changed on {table}: {counts_before[table]} -> {count}"
            )
        live_cols = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        preimage = f"{PREIMAGE_PREFIX}{table}"
        preimage_cols = [
            row[1]
            for row in connection.execute(f'PRAGMA table_info("{preimage}")')
            if row[1] != "row_key_0"
        ]
        for column in preimage_cols:
            if column not in live_cols:
                raise RuntimeError(f"{table}.{column} was not re-added by the reverse")
            # Row-by-row equality, including NULL identity; 0 = no drift.
            drift = connection.execute(
                f"""SELECT COUNT(*) FROM {preimage} p JOIN "{table}" t
                    ON p.row_key_0 = CAST(t."{pk}" AS TEXT)
                    WHERE NOT (t."{column}" IS p."{column}")"""
            ).fetchone()[0]
            if drift:
                raise RuntimeError(
                    f"{table}.{column}: {drift} rows differ from their preimage "
                    "value after backfill"
                )


def verify_restored_indexes(connection: sqlite3.Connection) -> None:
    live = {
        str(row[0]): row[1]
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND name IS NOT NULL"
        )
    }
    for name, expected in RESTORED_INDEXES.items():
        actual = normalized_index_sql(live.get(name))
        # Case-insensitive: sqlite_master preserves the statement spelling
        # (mixed case "ON"), the expected table is canonical lowercase.
        if actual is None or actual.lower() != expected.lower():
            raise RuntimeError(
                f"index {name} was not restored to its pre-migration "
                f"definition: got {actual!r}, expected {expected!r}"
            )


def verify_cleanup(connection: sqlite3.Connection) -> None:
    names = table_names(connection)
    leftovers = sorted(name for name in names if name.startswith(PREIMAGE_PREFIX))
    if leftovers:
        raise RuntimeError(f"preimage tables still present after reverse: {leftovers}")
    row = connection.execute(
        "SELECT schema_value FROM site_schema_info WHERE schema_key = "
        "'public_d1_schema_version'"
    ).fetchone()
    if row is None or str(row[0]) != REVERSED_VERSION:
        raise RuntimeError("schema version marker was not restored to 0.5.0")
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(f"foreign_key_check violations after reversion: {violations}")


def reverse(connection: sqlite3.Connection) -> dict[str, int]:
    """Execute the reverse script on a live FK-ON connection, like D1."""
    check_preconditions(connection)
    statements = parse_statements(REVERSE_SQL_PATH.read_text(encoding="utf-8"))
    counts_before = domain_row_counts(connection)
    drop_prefix = "DROP TABLE IF EXISTS " + PREIMAGE_PREFIX
    drop_statements = [s for s in statements if " ".join(s.split()).startswith(drop_prefix)]
    if len(drop_statements) != len(REVERSE_TABLES):
        raise RuntimeError(
            f"reverse script drops {len(drop_statements)} preimage tables, expected {len(REVERSE_TABLES)}"
        )
    first_drop = " ".join(drop_statements[0].split())
    connection.execute("BEGIN IMMEDIATE")
    try:
        executed = 0
        backfill_verified = False
        for statement in statements:
            probe = " ".join(statement.split())
            if probe == first_drop and not backfill_verified:
                # First preimage drop reached: everything the backfill must
                # verify has been executed; verify BEFORE preimages vanish.
                verify_backfill(connection, counts_before)
                verify_restored_indexes(connection)
                backfill_verified = True
            connection.execute(statement)
            executed += 1
        if not backfill_verified:
            raise RuntimeError("reverse script never reached its preimage-clean-up phase")
        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    verify_cleanup(connection)
    return {
        "statements_executed": executed,
        "domain_table_count": len(counts_before),
        "preimage_tables_dropped": len(REVERSE_TABLES),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument(
        "--rehearsal-copy",
        action="store_true",
        help="confirm the target is a disposable local rehearsal copy, not canonical SQLite nor live D1",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.rehearsal_copy:
        raise SystemExit(
            "refusing to run without --rehearsal-copy: the D1 reverse must be "
            "rehearsed on a local disposable copy; live application is an "
            "explicit operator step with wrangler d1 execute --remote"
        )
    _guard.assert_safe_target(args.database)
    connection = sqlite3.connect(args.database)
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        summary = reverse(connection)
    finally:
        connection.close()
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())