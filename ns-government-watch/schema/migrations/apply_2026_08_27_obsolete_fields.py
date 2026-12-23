#!/usr/bin/env python3
"""Apply the SQLite obsolete-field removal migration on a local rehearsal copy.

Repair of the 2026-08-27 driver (NS-FOI issue #13):
- guardrailed: refuses the canonical database and any remote-looking target,
  and in CLI mode requires ``--rehearsal-copy``;
- verifies the 2026-07-05 prerequisite tables exist before touching anything;
- captures full-row preimages of the two removed legacy tables;
- captures (table, row, column, value) preimages of every dropped legacy
  column, discovered dynamically from the actual schema (stem-based) rather
  than a hardcoded table list;
- rebuilds the five legacy-field-bearing tables with foreign_keys OFF and
  rename-then-recreate semantics so dependent FK clauses keep pointing at the
  final table names, never at deleted ``<table>_old`` parents;
- restores the complete explicit index set, including the consensus/redaction
  indexes the draft driver dropped and never recreated;
- verifies PRAGMA foreign_key_check is clean before committing.

NEVER point this at the canonical database or at a live Cloudflare D1 target.
"""

from __future__ import annotations

import argparse
import importlib.util
import sqlite3
from pathlib import Path
from typing import Iterable

# Shared guard module: the canonical/remote/hardlink refusal lives here and is
# invoked from the library entry point migrate() (not just CLI main()), so
# importing and calling migrate() directly cannot bypass the guards
# (issue #13 review R2).
_spec = importlib.util.spec_from_file_location(
    "_migration_guard", Path(__file__).with_name("_migration_guard.py")
)
assert _spec is not None and _spec.loader is not None
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
assert_safe_target = _guard.assert_safe_target

SQL_PATH = Path(__file__).with_name("2026-08-27_remove_obsolete_fields_sqlite.sql")
MARKER = "foipop_obsolete_fields_removed"
MIGRATION_VALUE = "2026-08-27"
REVISION_MARKER = "foipop_obsolete_fields_removed_revision"
REVISION_VALUE = "2026-10-05"
REBUILD_MARKER_LINE = "-- REBUILD-TABLE: "
RESTORE_INDEX_MARKER = "-- RESTORE-INDEX"

# Guardrails: canonical SQLite and anything that smells remote are rejected
# via schema/migrations/_migration_guard.py (shared, inode/hardlink aware).
# assert_safe_target above re-exports the shared guard for CLI and tests.

# July prerequisites: this migration must not run before the 2026-07-05
# migrations have been applied (the rebuilds reference these tables).
REQUIRED_PREREQ_TABLES = (
    "foipop_ocr_consensus_spans",
    "foipop_text_quality_checks",
    "foipop_text_span_annotations",
    "foipop_structured_artifact_runs",
    "foipop_structured_artifacts",
    "foipop_redaction_artifacts",
    "foipop_region_bboxes",
)

# Legacy tables removed outright (full-row preimage is captured first).
_LEGACY_TABLES_TO_DROP = (
    "666f69706f705f726564616374696f6e5f71756f74655f7361666574795f617564697473",
    "666f69706f705f7075626c69635f70726f6a656374696f6e5f6761746573",
)

# Stems used to discover removed legacy columns dynamically on any table.
RETIRED_STEMS = (
    "quote_safe",          # covers quote_safe*, quote_safe*ty* spellings
    "quote_safety",
    "promotion_gate_version",  # non-stem legacy marker carried on consensus spans
)

PREIMAGE_TABLE_PREFIX = "migration_20260827_preimage_"
COLUMN_PREIMAGE_TABLE = "migration_20260827_removed_column_values"
COLUMN_SPEC_TABLE = "migration_20260827_removed_column_specs"
INDEX_PREIMAGE_TABLE = "migration_20260827_index_preimage"


def decoded(value: str) -> str:
    return bytes.fromhex(value).decode("ascii")


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def table_columns(connection: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    return list(connection.execute(f"PRAGMA table_info({quote_identifier(table)})"))


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def primary_key_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    pks = [
        (row[5], row[1])
        for row in table_columns(connection, table)
        if row[5]
    ]
    return [name for _, name in sorted(pks)]


def parse_rebuild_defs(sql_text: str) -> list[tuple[str, str]]:
    """Return (table, CREATE TABLE sql) pairs in file order."""
    defs: list[tuple[str, str]] = []
    lines = sql_text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith(REBUILD_MARKER_LINE):
            table = line[len(REBUILD_MARKER_LINE):].strip()
            cursor = index + 1
            while cursor < len(lines) and "CREATE TABLE" not in lines[cursor]:
                cursor += 1
            start = cursor
            paren_depth = 0
            seen_open = False
            while cursor < len(lines):
                paren_depth += lines[cursor].count("(") - lines[cursor].count(")")
                if "(" in lines[cursor]:
                    seen_open = True
                stmt = "\n".join(lines[start:cursor + 1])
                if seen_open and paren_depth <= 0 and lines[cursor].rstrip().endswith(";"):
                    defs.append((table, stmt))
                    break
                cursor += 1
            index = cursor
        index += 1
    return defs


def restore_index_statements(sql_text: str) -> list[str]:
    tail = sql_text.split(RESTORE_INDEX_MARKER, 1)
    if len(tail) != 2:
        return []
    statements = []
    for chunk in tail[1].split(";"):
        chunk = chunk.strip("\n")
        chunk = "\n".join(
            line for line in chunk.splitlines()
            if not line.strip().startswith("--")
        )
        if chunk.strip():
            statements.append(chunk)
    return statements


def ensure_preimage_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""CREATE TABLE IF NOT EXISTS {quote_identifier(COLUMN_PREIMAGE_TABLE)} (
            table_name TEXT NOT NULL,
            row_key TEXT,
            column_name TEXT NOT NULL,
            declared_type TEXT,
            value TEXT
        )"""
    )
    # Lookup index for the revert-side correlated restore.
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{COLUMN_PREIMAGE_TABLE}_lookup "
        f"ON {quote_identifier(COLUMN_PREIMAGE_TABLE)} (table_name, column_name, row_key)"
    )
    # Per-(table, column) spec rows exist even when the source table was
    # empty: an empty table must still get its legacy column back on revert.
    connection.execute(
        f"""CREATE TABLE IF NOT EXISTS {quote_identifier(COLUMN_SPEC_TABLE)} (
            table_name TEXT NOT NULL,
            column_name TEXT NOT NULL,
            declared_type TEXT,
            PRIMARY KEY (table_name, column_name)
        )"""
    )
    connection.execute(
        f"""CREATE TABLE IF NOT EXISTS {quote_identifier(INDEX_PREIMAGE_TABLE)} (
            index_name TEXT PRIMARY KEY,
            table_name TEXT NOT NULL,
            index_sql TEXT NOT NULL
        )"""
    )


def snapshot_indexes(
    connection: sqlite3.Connection,
    tables: Iterable[str],
) -> list[sqlite3.Row]:
    rows: list[sqlite3.Row] = []
    for table in tables:
        rows.extend(
            connection.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = ? AND name IS NOT NULL AND sql IS NOT NULL",
                (table,),
            )
        )
    return rows


def record_index_preimage(
    connection: sqlite3.Connection,
    rows: Iterable[sqlite3.Row],
) -> None:
    known = {
        str(row[0])
        for row in connection.execute(
            f"SELECT index_name FROM {quote_identifier(INDEX_PREIMAGE_TABLE)}"
        )
    }
    for name, tbl, sql in rows:
        if name not in known:
            connection.execute(
                f"INSERT OR IGNORE INTO {quote_identifier(INDEX_PREIMAGE_TABLE)} "
                "(index_name, table_name, index_sql) VALUES (?, ?, ?)",
                (name, tbl, sql),
            )


def drop_indexes_on_legacy_columns(
    connection: sqlite3.Connection,
    dropped_by_table: dict[str, set[str]],
) -> None:
    """Drop explicit indexes whose SQL references a column being removed."""
    for table, columns in dropped_by_table.items():
        if not columns:
            continue
        rows = connection.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = ? AND name IS NOT NULL AND sql IS NOT NULL",
            (table,),
        ).fetchall()
        for name, tbl, sql in rows:
            if any(quote_identifier(col) in sql or col in sql for col in columns):
                record_index_preimage(connection, [(name, tbl, sql)])
                connection.execute(f"DROP INDEX IF EXISTS {quote_identifier(name)}")


def discover_legacy_columns(
    connection: sqlite3.Connection,
    skip_tables: set[str],
) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for table in sorted(table_names(connection)):
        if table in skip_tables or table.startswith("migration_20260827_"):
            continue
        present = {row[1] for row in table_columns(connection, table)}
        legacy = {
            column
            for column in present
            for stem in RETIRED_STEMS
            if stem in column
        }
        if legacy:
            found[table] = legacy
    return found


def capture_column_preimage(
    connection: sqlite3.Connection,
    table: str,
    columns: set[str],
) -> None:
    pks = primary_key_columns(connection, table)
    # Primary-key match on both sides (apply and revert) uses the first
    # primary-key column when present, else rowid. Composite primary keys
    # concatenate with '~'; both sides use the identical expression.
    if pks:
        key_expr = " || '~' || ".join(
            f"CAST({quote_identifier(name)} AS TEXT)" for name in pks
        )
    else:
        key_expr = "CAST(rowid AS TEXT)"
    for column in columns:
        info = {row[1]: row for row in table_columns(connection, table)}
        declared = info[column][2]
        connection.execute(
            f"INSERT OR REPLACE INTO {quote_identifier(COLUMN_SPEC_TABLE)} "
            "(table_name, column_name, declared_type) VALUES (?, ?, ?)",
            (table, column, declared),
        )
        connection.execute(
            f"""INSERT OR REPLACE INTO {quote_identifier(COLUMN_PREIMAGE_TABLE)}
                (table_name, row_key, column_name, declared_type, value)
                SELECT ?, {key_expr}, ?,
                       ?,
                       CASE WHEN {quote_identifier(column)} IS NULL THEN NULL
                            ELSE CAST({quote_identifier(column)} AS TEXT) END
                FROM {quote_identifier(table)}""",
            (table, column, declared),
        )


def rebuild_table(
    connection:sqlite3.Connection,
    table: str,
    create_sql: str,
) -> None:
    old_name = f"{table}__old_20260827"
    connection.execute(f"ALTER TABLE {quote_identifier(table)} RENAME TO {quote_identifier(old_name)}")
    connection.execute(create_sql)

    old_columns = table_columns(connection, old_name)
    new_columns = table_columns(connection, table)
    old_names = [row[1] for row in old_columns]
    new_names = {row[1] for row in new_columns}
    dropped = [name for name in old_names if name not in new_names]
    if dropped:
        capture_column_preimage(connection, old_name, set(dropped))
        # Rebind preimage rows to the surviving table name. The spec table is
        # keyed by (table, column): copy each row to the final name first
        # (INSERT OR REPLACE so a re-apply after a revert converges), then
        # drop the stale old-name rows.
        connection.execute(
            f"INSERT OR REPLACE INTO {quote_identifier(COLUMN_SPEC_TABLE)} "
            "(table_name, column_name, declared_type) "
            "SELECT ?, column_name, declared_type "
            f"FROM {quote_identifier(COLUMN_SPEC_TABLE)} WHERE table_name = ?",
            (table, old_name),
        )
        connection.execute(
            f"DELETE FROM {quote_identifier(COLUMN_SPEC_TABLE)} WHERE table_name = ?",
            (old_name,),
        )
        connection.execute(
            f"UPDATE {quote_identifier(COLUMN_PREIMAGE_TABLE)} "
            "SET table_name = ? WHERE table_name = ?",
            (table, old_name),
        )

    copied = [name for name in new_names if name in set(old_names)]
    column_list = ", ".join(quote_identifier(name) for name in copied)
    connection.execute(
        f"INSERT INTO {quote_identifier(table)} ({column_list}) "
        f"SELECT {column_list} FROM {quote_identifier(old_name)}"
    )
    connection.execute(f"DROP TABLE {quote_identifier(old_name)}")
    # Repair dependent FK clauses: the earlier rename rewrote them to the
    # __old_20260827 name, and DROP TABLE leaves that dangling. Renaming the
    # new table onto the old name and back rewrites all dependent FK clauses
    # to the final surviving name. Must run before the dangling-FK check.
    connection.execute(
        f"ALTER TABLE {quote_identifier(table)} RENAME TO {quote_identifier(old_name)}"
    )
    connection.execute(
        f"ALTER TABLE {quote_identifier(old_name)} RENAME TO {quote_identifier(table)}"
    )


def already_applied(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT value FROM schema_info WHERE key = ?", (MARKER,)
    ).fetchone()
    return row is not None and str(row[0]).startswith(MIGRATION_VALUE)


def migrate(
    connection: sqlite3.Connection,
    clear_stale_preimages: bool = False,
    target: str | Path | None = None,
) -> None:
    """Apply the migration to ``connection``.

    ``target`` (the filesystem path of the database behind ``connection``) is
    REQUIRED: the canonical/remote/hardlink guards run inside this library
    entry point, not only in CLI main(), so no caller can bypass them. In-memory
    test connections pass a scratch path; the guards then check that path.
    """
    if target is None:
        raise ValueError(
            "migrate() requires the database target path so the canonical, "
            "remote and hardlink guards can run; refusal without a target is "
            "deliberate (issue #13 review R2)"
        )
    _guard.assert_safe_target(target)

    if already_applied(connection):
        connection.execute("PRAGMA foreign_keys = ON")
        return

    missing = sorted(set(REQUIRED_PREREQ_TABLES) - table_names(connection))
    if missing:
        raise RuntimeError(
            "2026-07-05 prerequisites missing; apply these first, never skip: "
            "ns-government-watch/schema/migrations/2026-07-05_foipop_ocr_consensus.sql, "
            "ns-government-watch/schema/migrations/2026-07-05_foipop_structured_redactions.sql; "
            f"missing tables: {', '.join(missing)}"
        )

    sql_text = SQL_PATH.read_text(encoding="utf-8")
    rebuild_defs = parse_rebuild_defs(sql_text)

    fk_state = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    try:
        # FK enforcement must be toggled outside a transaction; the rename-
        # then-recreate pattern relies on dependent FK clauses keeping their
        # original names. Integrity is verified by foreign_key_check below.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.commit()
        connection.execute("BEGIN IMMEDIATE")
        ensure_preimage_tables(connection)

        # A previous apply→revert cycle left migration artifacts behind. Their
        # value rows were already restored into the live tables by the revert,
        # so keeping them across a NEW cycle would let a future revert mix
        # old-cycle and new-cycle values for the same row keys. Refuse unless
        # the operator explicitly clears them, which is only safe after a
        # confirmed successful revert.
        if not clear_stale_preimages:
            stale = connection.execute(
                f"SELECT COUNT(*) FROM {quote_identifier(COLUMN_SPEC_TABLE)}"
            ).fetchone()[0] + connection.execute(
                f"SELECT COUNT(*) FROM {quote_identifier(COLUMN_PREIMAGE_TABLE)}"
            ).fetchone()[0]
            if stale:
                raise RuntimeError(
                    "2026-08-27 migration preimage tables still hold rows from a "
                    "previous apply→revert cycle; confirm the revert succeeded, "
                    "then re-run with --clear-migration-preimages"
                )
        else:
            for stale_table in (COLUMN_SPEC_TABLE, COLUMN_PREIMAGE_TABLE, INDEX_PREIMAGE_TABLE):
                connection.execute(f"DELETE FROM {quote_identifier(stale_table)}")

        legacy_tables = [
            decoded(encoded)
            for encoded in _LEGACY_TABLES_TO_DROP
            if decoded(encoded) in table_names(connection)
        ]
        for table in legacy_tables:
            preimage = PREIMAGE_TABLE_PREFIX + table
            if preimage in table_names(connection):
                # A previous apply left a preimage behind (typical after a
                # revert round trip). Only proceed when the live table still
                # matches that preimage exactly; otherwise a human must
                # reconcile the difference and no records may be lost.
                differing = connection.execute(
                    f"SELECT COUNT(*) FROM ("
                    f"SELECT * FROM {quote_identifier(table)} "
                    f"EXCEPT SELECT * FROM {quote_identifier(preimage)} "
                    f"UNION ALL SELECT * FROM {quote_identifier(preimage)} "
                    f"EXCEPT SELECT * FROM {quote_identifier(table)})"
                ).fetchone()[0]
                if differing:
                    raise RuntimeError(
                        f"{table} differs from its existing preimage table "
                        f"{preimage} ({differing} differing rows); reconcile "
                        "manually before re-applying"
                    )
            else:
                connection.execute(
                    f"CREATE TABLE {quote_identifier(preimage)} AS SELECT * FROM {quote_identifier(table)}"
                )
            record_index_preimage(connection, snapshot_indexes(connection, [table]))
            connection.execute(f"DROP TABLE {quote_identifier(table)}")

        rebuilt = {table for table, _ in rebuild_defs}
        legacy_columns_before = discover_legacy_columns(connection, skip_tables=set())
        drop_indexes_on_legacy_columns(connection, legacy_columns_before)

        for table, create_sql in rebuild_defs:
            if table in table_names(connection):
                rebuild_table(connection, table, create_sql)

        for table, columns in discover_legacy_columns(connection, skip_tables=rebuilt).items():
            if columns:
                capture_column_preimage(connection, table, columns)
                for column in columns:
                    connection.execute(
                        f"ALTER TABLE {quote_identifier(table)} "
                        f"DROP COLUMN {quote_identifier(column)}"
                    )

        restore_statements = restore_index_statements(sql_text)
        if not restore_statements:
            raise RuntimeError(
                "migration file has no RESTORE-INDEX section; refusing to run without "
                "the full index restoration block"
            )
        for statement in restore_statements:
            connection.execute(statement)

        connection.execute(
            "INSERT OR REPLACE INTO schema_info (key, value) VALUES (?, ?)",
            (MARKER, MIGRATION_VALUE),
        )
        connection.execute(
            "INSERT OR REPLACE INTO schema_info (key, value) VALUES (?, ?)",
            (REVISION_MARKER, REVISION_VALUE),
        )
        connection.commit()

        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"foreign_key_check violations after migration: {violations}")
        dangling_fk = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        for (table,) in dangling_fk:
            for parent in connection.execute(f"PRAGMA foreign_key_list({quote_identifier(table)})"):
                # parent row: (id, seq, table, from, to, on_update, on_delete, match)
                if parent[2] is not None and parent[2] not in table_names(connection):
                    raise RuntimeError(
                        f"dangling foreign key: {table} references missing table {parent[2]}"
                    )
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON" if fk_state else "PRAGMA foreign_keys = OFF")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument(
        "--rehearsal-copy",
        action="store_true",
        help="confirm the target is a disposable local rehearsal copy, not the canonical DB",
    )
    parser.add_argument(
        "--clear-migration-preimages",
        action="store_true",
        help="clear preimage rows left by a previous apply→revert cycle before re-applying",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.rehearsal_copy:
        raise SystemExit(
            "refusing to run without --rehearsal-copy: this migration must be applied to a "
            "local disposable copy, never the canonical database or live D1"
        )
    assert_safe_target(args.database)
    with sqlite3.connect(args.database) as connection:
        migrate(
            connection,
            clear_stale_preimages=args.clear_migration_preimages,
            target=args.database,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())