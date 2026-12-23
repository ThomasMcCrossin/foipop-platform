#!/usr/bin/env python3
"""Reverse the 2026-07-05 SQLite prerequisite migrations on a local rehearsal copy.

Drops the tables and indexes created by
  ns-government-watch/schema/migrations/2026-07-05_foipop_ocr_consensus.sql
  ns-government-watch/schema/migrations/2026-07-05_foipop_structured_redactions.sql
and clears their schema_info markers.

Honest limits: these migrations are additive. Once consensus/redaction
evidence has been imported, reversing them destroys that imported evidence --
it cannot be reconstructed. This driver therefore:
- refuses to run while the 2026-08-27 migration marker is present (reverse
  the later migration first);
- captures a full-row preimage of every non-empty July table under
  migration_revert_preimage_20260705_<table> unless --accept-data-loss.
Guardrailed like the apply script: refuses canonical/remote targets, needs
--rehearsal-copy, and the destructive drop additionally needs
--confirm-destructive.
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

PREIMAGE_PREFIX = "migration_revert_preimage_20260705_"

# Bottom-up drop order (dependents before parents).
JULY_TABLES = (
    "foipop_targeted_vision_followups",
    "foipop_text_span_annotations",
    "foipop_text_quality_checks",
    "foipop_ocr_consensus_spans",
    "foipop_ocr_candidate_texts",
    "foipop_redaction_artifacts",
    "foipop_public_projection_gates",
    "foipop_structured_artifacts",
    "foipop_region_bboxes",
    "foipop_structured_artifact_runs",
    "foipop_ocr_candidate_runs",
)
JULY_INDEXES = (
    "idx_foipop_ocr_candidate_texts_page",
    "idx_foipop_ocr_consensus_spans_page",
    "idx_foipop_text_quality_checks_span",
    "idx_foipop_targeted_vision_followups_status",
    "idx_foipop_region_bboxes_region",
    "idx_foipop_structured_artifacts_region",
    "idx_foipop_redaction_artifacts_region",
)
JULY_SCHEMA_INFO_KEYS = (
    "foipop_ocr_consensus_schema",
    "foipop_structured_redaction_schema",
    "foipop_structured_artifact_schema",
)
AUGUST_MARKER = "foipop_obsolete_fields_removed"


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def indexes_attached(connection: sqlite3.Connection, table: str) -> list[str]:
    """Explicit index names attached to a table.

    Dropping a table removes its indexes implicitly; counting here (before the
    drop) is what the first rehearsal got wrong -- receipt reported
    dropped_indexes: 0 because every July table dropped cleanly before the old
    index loop could ever see them (review R3).
    """
    return [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = ? AND name IS NOT NULL",
            (table,),
        )
    ]


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def revert(
    connection: sqlite3.Connection,
    accept_data_loss: bool,
    target: str | Path | None = None,
) -> dict[str, int]:
    """Reverse the July migrations on ``connection``.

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
    marker = connection.execute(
        "SELECT value FROM schema_info WHERE key = ?", (AUGUST_MARKER,)
    ).fetchone()
    if marker is not None:
        raise RuntimeError(
            "2026-08-27 marker present; reverse that migration first "
            "(revert_2026_08_27_obsolete_fields.py)"
        )
    summary = {"preimaged_tables": 0, "dropped_tables": 0, "dropped_indexes": 0}
    fk_state = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.commit()
        connection.execute("BEGIN IMMEDIATE")

        for table in JULY_TABLES:
            if table not in names:
                continue
            row_count = connection.execute(
                f"SELECT COUNT(*) FROM {quote_identifier(table)}"
            ).fetchone()[0]
            if row_count:
                preimage = PREIMAGE_PREFIX + table
                if preimage not in names:
                    connection.execute(
                        f"CREATE TABLE {quote_identifier(preimage)} "
                        f"AS SELECT * FROM {quote_identifier(table)}"
                    )
                    summary["preimaged_tables"] += 1
                elif not accept_data_loss:
                    raise RuntimeError(f"{table} holds {row_count} rows and --accept-data-loss was not set")
            summary["dropped_indexes"] += len(indexes_attached(connection, table))
            connection.execute(f"DROP TABLE {quote_identifier(table)}")
            summary["dropped_tables"] += 1

        for key in JULY_SCHEMA_INFO_KEYS:
            connection.execute("DELETE FROM schema_info WHERE key = ?", (key,))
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
    parser.add_argument("--rehearsal-copy", action="store_true")
    parser.add_argument(
        "--confirm-destructive",
        action="store_true",
        help="required: this reverses additive migrations and drops their tables",
    )
    parser.add_argument(
        "--accept-data-loss",
        action="store_true",
        help="confirm imported consensus/redaction rows will be lost beyond the preimage copy",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.rehearsal_copy:
        raise SystemExit("refusing to run without --rehearsal-copy: local disposable copies only")
    if not args.confirm_destructive:
        raise SystemExit("refusing to run without --confirm-destructive")
    assert_safe_target(args.database)
    with sqlite3.connect(args.database) as connection:
        summary = revert(
            connection,
            accept_data_loss=args.accept_data_loss,
            target=args.database,
        )
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())