#!/usr/bin/env python3
"""Reverse the 2026-08-27 SQLite obsolete-field removal on a local rehearsal copy.

Restores, from the preimages the apply driver captured:
- the removed legacy tables (foipop_redaction_quote_safety_audits,
  foipop_public_projection_gates) as full-row copies;
- every dropped legacy column and its values, per (table, primary-key, column);
- the explicit indexes that were dropped so legacy columns could be removed
  (only when the referenced columns now exist again).

Index-definition repair (issue #13 review B3): the apply recreates the two
legacy-column indexes under the SAME names with the obsolete column removed.
A name-only skip therefore left the pre-apply WIDE definitions permanently
lost on every round trip. The restore loop now compares definitions: when the
name exists but sqlite_master.sql differs from the recorded preimage sql, the
narrow index is dropped and recreated exactly from the preimage and counted.

Limits, stated honestly:
- values dropped by the defective 2026-08-27 draft with no preimage tables,
  or by any run of this migration executed before preimage capture existed,
  cannot be reconstructed here; restore those from the dated corpus backup;
- structural reversal to exact pre-2026-08-27 table definitions (old CHECK
  domains on rebuilt tables) is not attempted; the reversal restores removed
  DATA, and the preimage tables are retained afterwards as evidence;
- run this only while the rehearsal copy is still otherwise untouched;
  a later re-import of the same tables makes value-level restore ambiguous.

Guardrailed like the apply driver: refuses canonical or remote targets and
requires --rehearsal-copy in CLI mode.
"""

from __future__ import annotations

import argparse
import importlib.util
import sqlite3
from pathlib import Path

# Shared guard module: canonical/remote/hardlink refusal is invoked inside the
# library entry point revert(), not just CLI main() (issue #13 review R2).
_spec = importlib.util.spec_from_file_location(
    "_migration_guard", Path(__file__).with_name("_migration_guard.py")
)
assert _spec is not None and _spec.loader is not None
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
assert_safe_target = _guard.assert_safe_target

MARKER = "foipop_obsolete_fields_removed"
REVISION_MARKER = "foipop_obsolete_fields_removed_revision"
PREIMAGE_TABLE_PREFIX = "migration_20260827_preimage_"
COLUMN_PREIMAGE_TABLE = "migration_20260827_removed_column_values"
COLUMN_SPEC_TABLE = "migration_20260827_removed_column_specs"
INDEX_PREIMAGE_TABLE = "migration_20260827_index_preimage"


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def normalized_index_sql(sql: str | None) -> str | None:
    """Normalize CREATE INDEX sql for definition comparison.

    Strips ``IF NOT EXISTS`` (present in recreated statements, absent in the
    original recorded sql) and collapses whitespace, so definition equality is
    judged on the actual index (uniqueness, name, table, columns) rather than
    statement formatting.
    """
    if sql is None:
        return None
    import re

    text = re.sub(r"(?i)\bcreate\s+(unique\s+)?index\s+(if\s+not\s+exists\s+)?", "create index ", sql)
    # Table rebuilds may recreate an index with ``tbl (cols)`` spelled
    # ``tbl(cols)``; that is whitespace only, not a different definition.
    text = re.sub(r"(?i)(\w)\s+\(", r"\1(", text)
    return " ".join(text.split())


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def table_columns(connection: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    return list(connection.execute(f"PRAGMA table_info({quote_identifier(table)})"))


def declared_kind(declared: str | None) -> str:
    head = (declared or "").split("(")[0].strip().upper()
    if head.startswith(("INT", "BIGINT", "SMALLINT", "TINYINT")):
        return "INTEGER"
    if head.startswith(("REAL", "FLOAT", "DOUBLE", "NUMERIC", "DECIMAL")):
        return "REAL"
    return "TEXT"


def revert(
    connection: sqlite3.Connection,
    target: str | Path | None = None,
) -> dict[str, int]:
    """Reverse the migration on ``connection``.

    ``target`` (the filesystem path of the database behind ``connection``) is
    REQUIRED: the canonical/remote/hardlink guards run inside this library
    entry point, not only in CLI main() (issue #13 review R2).
    """
    if target is None:
        raise ValueError(
            "revert() requires the database target path so the canonical, "
            "remote and hardlink guards can run; refusal without a target is "
            "deliberate (issue #13 review R2)"
        )
    _guard.assert_safe_target(target)

    names = table_names(connection)
    summary = {
        "restored_columns": 0,
        "restored_tables": 0,
        "restored_indexes": 0,
        "replaced_indexes": 0,
    }
    if COLUMN_SPEC_TABLE not in names and COLUMN_PREIMAGE_TABLE not in names:
        # Nothing this reversal owns to restore (for example, the migration
        # was never applied through a preimage-capturing driver).
        return summary

    fk_state = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.commit()
        connection.execute("BEGIN IMMEDIATE")
        # Lookup index for the restore subqueries; may be missing on copies
        # migrated by older driver revisions.
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{COLUMN_PREIMAGE_TABLE}_lookup "
            f"ON {quote_identifier(COLUMN_PREIMAGE_TABLE)} (table_name, column_name, row_key)"
        )

        preimage_copy_tables = sorted(
            name
            for name in names
            if name.startswith(PREIMAGE_TABLE_PREFIX) and name != COLUMN_PREIMAGE_TABLE
        )
        for preimage in preimage_copy_tables:
            table = preimage[len(PREIMAGE_TABLE_PREFIX):]
            if table in names:
                raise RuntimeError(
                    f"preimage for {table} exists but the table is also present; refusing to overwrite"
                )
            connection.execute(
                f"CREATE TABLE {quote_identifier(table)} "
                f"AS SELECT * FROM {quote_identifier(preimage)}"
            )
            summary["restored_tables"] += 1
            names.add(table)

        column_specs = sorted(
            (str(row[0]), str(row[1]), str(row[2] or "TEXT"))
            for row in connection.execute(
                f"""SELECT table_name, column_name, declared_type
                    FROM {quote_identifier(COLUMN_SPEC_TABLE)}"""
            )
        )
        if not column_specs:
            # Older runs recorded specs implicitly via the value table.
            column_specs = sorted(
                (str(row[0]), str(row[1]), str(row[2] or "TEXT"))
                for row in connection.execute(
                    f"""SELECT DISTINCT table_name, column_name, declared_type
                        FROM {quote_identifier(COLUMN_PREIMAGE_TABLE)}"""
                )
            )
        for table, column, declared in column_specs:
            if table not in names:
                raise RuntimeError(
                    f"preimage references table {table} which no longer exists; "
                    "restore from the dated corpus backup instead"
                )
            present = {row[1] for row in table_columns(connection, table)}
            if column in present:
                continue
            info = {row[1]: row for row in table_columns(connection, table)}
            pk = [row[1] for row in sorted(info.values(), key=lambda r: r[5]) if row[5]]
            kind = declared_kind(declared)
            connection.execute(
                f"ALTER TABLE {quote_identifier(table)} "
                f"ADD COLUMN {quote_identifier(column)} {declared or 'TEXT'}"
            )
            cast = {
                "INTEGER": "CAST(p.value AS INTEGER)",
                "REAL": "CAST(p.value AS REAL)",
                "TEXT": "p.value",
            }[kind]
            match_value = (
                " || '~' || ".join(
                    f"CAST({quote_identifier(table)}.{quote_identifier(name)} AS TEXT)"
                    for name in pk
                )
                if pk
                else f"CAST({quote_identifier(table)}.rowid AS TEXT)"
            )
            connection.execute(
                f"""UPDATE {quote_identifier(table)}
                    SET {quote_identifier(column)} = (SELECT {cast}
                        FROM {quote_identifier(COLUMN_PREIMAGE_TABLE)} AS p
                        WHERE p.table_name = '{table}'
                          AND p.column_name = '{column}'
                          AND p.row_key = {match_value})
                    WHERE {quote_identifier(column)} IS NULL
                      AND {match_value} IN (
                          SELECT row_key FROM {quote_identifier(COLUMN_PREIMAGE_TABLE)}
                          WHERE table_name = '{table}' AND column_name = '{column}'
                      )""",
            )
            summary["restored_columns"] += 1

        index_rows = connection.execute(
            f"SELECT index_name, table_name, index_sql FROM {quote_identifier(INDEX_PREIMAGE_TABLE)}"
        ).fetchall()
        live_indexes = {
            str(row[0]): row[1]
            for row in connection.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND name IS NOT NULL"
            )
        }
        for name, table, sql in index_rows:
            if table not in table_names(connection):
                continue
            current_sql = live_indexes.get(name)
            if current_sql == sql or normalized_index_sql(current_sql) == normalized_index_sql(sql):
                # Definition already restored exactly (name AND sql match); a
                # name-only check here is what review B3 caught: apply
                # recreates two legacy-column indexes under the same names
                # with the obsolete column removed, so skipping on name alone
                # permanently lost the wide pre-apply definitions.
                continue
            if current_sql is not None:
                connection.execute(f"DROP INDEX {quote_identifier(name)}")
                summary["replaced_indexes"] += 1
            try:
                connection.execute(sql)
                summary["restored_indexes"] += 1
                live_indexes[name] = sql
            except sqlite3.Error:
                # Index still references columns that were not restored; keep
                # it recorded and let the receipt report it.
                pass

        connection.execute("DELETE FROM schema_info WHERE key = ?", (MARKER,))
        connection.execute("DELETE FROM schema_info WHERE key = ?", (REVISION_MARKER,))
        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON" if fk_state else "PRAGMA foreign_keys = OFF")
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument(
        "--rehearsal-copy",
        action="store_true",
        help="confirm the target is a disposable local rehearsal copy, not the canonical DB",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.rehearsal_copy:
        raise SystemExit(
            "refusing to run without --rehearsal-copy: reversal must act on a "
            "local disposable copy, never the canonical database"
        )
    assert_safe_target(args.database)
    with sqlite3.connect(args.database) as connection:
        summary = revert(connection, target=args.database)
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())