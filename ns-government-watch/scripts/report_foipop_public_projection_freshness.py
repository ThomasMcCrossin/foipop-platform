#!/usr/bin/env python3
"""Report FOIPOP public projection freshness from canonical SQLite."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402


MISSING = "(missing)"
INVALID_JSON = "(invalid_json)"
BLANK = "(blank)"

QUARANTINED_RUN_MARKERS = {
    "foi-exec-191": {
        "marker": "FOI-EXEC-191",
        "message": "FOI-EXEC-191 is superseded by corrected FOI-EXEC-192; do not import",
    },
    "foi-exec-197": {
        "marker": "FOI-EXEC-197",
        "message": "FOI-EXEC-197 selected packets but produced no output JSONL; relaunch before import",
    },
}

METADATA_SCAN_TABLES = {
    "foipop_packages": ("metadata_json", "raw_json", "source_url", "download_url"),
    "foipop_public_artifacts": ("object_key", "source_url", "metadata_json"),
    "foipop_page_regions": ("raw_json",),
    "foipop_site_exports": ("route", "raw_json"),
    "foipop_search_chunks": ("route", "raw_json"),
    "foipop_facet_counts": ("route_scope", "raw_json"),
}


def read_json(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return INVALID_JSON


def sqlite_readonly_uri(database: Path) -> str:
    return f"file:{quote(str(database.resolve()), safe='/')}?mode=ro"


def connect_readonly(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(sqlite_readonly_uri(database), uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in connection.execute(f"PRAGMA table_info({quote_identifier(table)})")}


def scalar(connection: sqlite3.Connection, sql: str, parameters: Sequence[Any] = ()) -> Any:
    row = connection.execute(sql, parameters).fetchone()
    return None if row is None else row[0]


def count_table(connection: sqlite3.Connection, table: str) -> int:
    return int(scalar(connection, f"SELECT COUNT(*) FROM {quote_identifier(table)}") or 0)


def sorted_counter(counter: Counter[str]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def count_by_column(connection: sqlite3.Connection, table: str, column: str) -> dict[str, int]:
    if not table_exists(connection, table) or column not in column_names(connection, table):
        return {}
    rows = connection.execute(
        f"""
        SELECT COALESCE(NULLIF(CAST({quote_identifier(column)} AS TEXT), ''), ?) AS value,
               COUNT(*) AS count
        FROM {quote_identifier(table)}
        GROUP BY value
        ORDER BY value
        """,
        (BLANK,),
    )
    return {str(row["value"]): int(row["count"]) for row in rows}


def latest_value(connection: sqlite3.Connection, table: str, column: str) -> str | None:
    if not table_exists(connection, table) or column not in column_names(connection, table):
        return None
    value = scalar(connection, f"SELECT MAX({quote_identifier(column)}) FROM {quote_identifier(table)}")
    return None if value is None else str(value)


def table_status(connection: sqlite3.Connection, table: str) -> dict[str, Any]:
    if not table_exists(connection, table):
        return {"table": table, "exists": False, "total": 0}
    return {"table": table, "exists": True, "total": count_table(connection, table)}


def route_counts(connection: sqlite3.Connection, table: str) -> dict[str, Any]:
    status = table_status(connection, table)
    if not status["exists"]:
        return {
            **status,
            "prefix_counts": {
                "/records/*": 0,
                "/foipop/*": 0,
                "blank_or_null": 0,
                "other": 0,
            },
        }
    if "route" not in column_names(connection, table):
        return {
            **status,
            "route_column_exists": False,
            "prefix_counts": {
                "/records/*": 0,
                "/foipop/*": 0,
                "blank_or_null": 0,
                "other": status["total"],
            },
        }

    quoted_table = quote_identifier(table)
    route_column = quote_identifier("route")
    blank_or_null = int(
        scalar(
            connection,
            f"SELECT COUNT(*) FROM {quoted_table} WHERE {route_column} IS NULL OR {route_column} = ''",
        )
        or 0
    )
    records = int(
        scalar(connection, f"SELECT COUNT(*) FROM {quoted_table} WHERE {route_column} LIKE '/records/%'")
        or 0
    )
    foipop = int(
        scalar(connection, f"SELECT COUNT(*) FROM {quoted_table} WHERE {route_column} LIKE '/foipop/%'")
        or 0
    )
    other = max(0, int(status["total"]) - blank_or_null - records - foipop)
    return {
        **status,
        "route_column_exists": True,
        "prefix_counts": {
            "/records/*": records,
            "/foipop/*": foipop,
            "blank_or_null": blank_or_null,
            "other": other,
        },
    }


def site_exports_report(connection: sqlite3.Connection) -> dict[str, Any]:
    table = "foipop_site_exports"
    status = table_status(connection, table)
    return {
        **status,
        "by_export_type": count_by_column(connection, table, "export_type"),
        "latest_generated_at": latest_value(connection, table, "generated_at"),
    }


def canonical_projection_completeness(connection: sqlite3.Connection) -> dict[str, Any]:
    """Compare stable canonical package identities with projected HTML routes."""
    if not table_exists(connection, "foipop_packages"):
        return {
            "canonical_table_exists": False,
            "canonical_stable_record_count": 0,
            "projected_document_route_count": 0,
            "counts_match": False,
            "missing_asset_ids": [],
            "extra_asset_ids": [],
            "missing_source_metadata_count": 0,
            "catalog_fallback_count": 0,
        }

    package_columns = column_names(connection, "foipop_packages")
    canonical_rows = connection.execute(
        "SELECT * FROM foipop_packages "
        "WHERE asset_id IS NOT NULL AND trim(CAST(asset_id AS TEXT)) <> '' "
        "ORDER BY asset_id"
    ).fetchall()
    canonical_ids = {str(row["asset_id"]) for row in canonical_rows}
    projected_ids: set[str] = set()
    if table_exists(connection, "foipop_site_exports"):
        export_columns = column_names(connection, "foipop_site_exports")
        if {"export_type", "route"}.issubset(export_columns):
            for row in connection.execute(
                "SELECT route FROM foipop_site_exports "
                "WHERE export_type = 'record_html' AND route LIKE '/records/%'"
            ):
                route = str(row["route"] or "")
                asset_id = route.removeprefix("/records/").strip("/")
                if asset_id and "/" not in asset_id and "." not in asset_id:
                    projected_ids.add(asset_id)

    source_columns = [name for name in ("source_url", "download_url") if name in package_columns]
    catalog_column = "catalog_permalink" if "catalog_permalink" in package_columns else None
    missing_source = 0
    catalog_fallback = 0
    for row in canonical_rows:
        has_source = any(row[name] and str(row[name]).strip() for name in source_columns)
        if not has_source:
            missing_source += 1
            if catalog_column and row[catalog_column] and str(row[catalog_column]).strip():
                catalog_fallback += 1

    missing = sorted(canonical_ids - projected_ids)
    extra = sorted(projected_ids - canonical_ids)
    return {
        "canonical_table_exists": True,
        "canonical_stable_record_count": len(canonical_ids),
        "projected_document_route_count": len(projected_ids),
        "counts_match": len(canonical_ids) == len(projected_ids),
        "complete": not missing and not extra,
        "missing_asset_ids": missing,
        "extra_asset_ids": extra,
        "missing_source_metadata_count": missing_source,
        "catalog_fallback_count": catalog_fallback,
    }


def facet_counts_report(connection: sqlite3.Connection) -> dict[str, Any]:
    table = "foipop_facet_counts"
    status = table_status(connection, table)
    result_count_sum = None
    if status["exists"] and "result_count" in column_names(connection, table):
        result_count_sum = int(
            scalar(connection, f"SELECT COALESCE(SUM(result_count), 0) FROM {quote_identifier(table)}") or 0
        )
    return {
        **status,
        "by_facet_name": count_by_column(connection, table, "facet_name"),
        "result_count_sum": result_count_sum,
        "latest_generated_at": latest_value(connection, table, "generated_at"),
    }


def page_regions_report(connection: sqlite3.Connection) -> dict[str, Any]:
    table = "foipop_page_regions"
    status = table_status(connection, table)
    strategy_counts: Counter[str] = Counter()
    artifact_kind_counts: Counter[str] = Counter()

    if status["exists"] and "raw_json" in column_names(connection, table):
        for row in connection.execute(f"SELECT raw_json FROM {quote_identifier(table)}"):
            raw = read_json(row["raw_json"])
            if raw == INVALID_JSON:
                strategy_counts[INVALID_JSON] += 1
                artifact_kind_counts[INVALID_JSON] += 1
                continue
            if not isinstance(raw, dict):
                strategy_counts[MISSING] += 1
                artifact_kind_counts[MISSING] += 1
                continue

            representation = raw.get("public_representation")
            strategy = None
            if isinstance(representation, dict):
                strategy = representation.get("strategy")
            if isinstance(strategy, str) and strategy.strip():
                strategy_counts[strategy.strip()] += 1
            else:
                strategy_counts[MISSING] += 1

            output = raw.get("output")
            artifact_spec = output.get("artifact_spec") if isinstance(output, dict) else None
            artifact_kind = artifact_spec.get("kind") if isinstance(artifact_spec, dict) else None
            if isinstance(artifact_kind, str) and artifact_kind.strip():
                artifact_kind_counts[artifact_kind.strip()] += 1
            else:
                artifact_kind_counts[MISSING] += 1

    return {
        **status,
        "by_region_type": count_by_column(connection, table, "region_type"),
        "raw_json": {
            "public_representation_strategy_counts": sorted_counter(strategy_counts),
            "output_artifact_spec_kind_counts": sorted_counter(artifact_kind_counts),
        },
    }


def public_artifacts_report(connection: sqlite3.Connection) -> dict[str, Any]:
    table = "foipop_public_artifacts"
    status = table_status(connection, table)
    if not status["exists"]:
        return {
            **status,
            "by_content_type": {},
            "optimized_image_artifacts": {"avif": 0, "webp": 0, "total": 0},
        }

    columns = column_names(connection, table)
    content_type_column = quote_identifier("content_type") if "content_type" in columns else "NULL"
    object_key_column = quote_identifier("object_key") if "object_key" in columns else "NULL"
    quoted_table = quote_identifier(table)
    avif = int(
        scalar(
            connection,
            f"""
            SELECT COUNT(*) FROM {quoted_table}
            WHERE lower(COALESCE({content_type_column}, '')) = 'image/avif'
               OR lower(COALESCE({object_key_column}, '')) LIKE '%.avif'
            """,
        )
        or 0
    )
    webp = int(
        scalar(
            connection,
            f"""
            SELECT COUNT(*) FROM {quoted_table}
            WHERE lower(COALESCE({content_type_column}, '')) = 'image/webp'
               OR lower(COALESCE({object_key_column}, '')) LIKE '%.webp'
            """,
        )
        or 0
    )
    return {
        **status,
        "by_content_type": count_by_column(connection, table, "content_type"),
        "optimized_image_artifacts": {"avif": avif, "webp": webp, "total": avif + webp},
    }


def db_health_report(connection: sqlite3.Connection) -> dict[str, Any]:
    quick_check_rows = [str(row[0]) for row in connection.execute("PRAGMA quick_check")]
    return {
        "quick_check": quick_check_rows,
        "page_count": int(scalar(connection, "PRAGMA page_count") or 0),
        "freelist_count": int(scalar(connection, "PRAGMA freelist_count") or 0),
    }


def marker_hits(value: Any) -> list[str]:
    normalized = str(value).lower().replace("_", "-")
    return [needle for needle in QUARANTINED_RUN_MARKERS if needle in normalized]


def short_evidence(value: Any, limit: int = 220) -> str:
    compact = " ".join(str(value).split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def add_quarantine_match(
    matches: dict[str, dict[str, Any]],
    *,
    needle: str,
    source: str,
    location: str,
    evidence: Any,
    seen: set[tuple[str, str, str]],
) -> None:
    marker = QUARANTINED_RUN_MARKERS[needle]["marker"]
    key = (marker, source, location)
    if key in seen:
        return
    seen.add(key)
    warning = matches.setdefault(
        marker,
        {
            "marker": marker,
            "message": QUARANTINED_RUN_MARKERS[needle]["message"],
            "matches": [],
        },
    )
    warning["matches"].append(
        {
            "source": source,
            "location": location,
            "evidence": short_evidence(evidence),
        }
    )


def quarantine_warnings(
    connection: sqlite3.Connection,
    *,
    database: Path,
    scan_paths: Sequence[Path],
) -> list[dict[str, Any]]:
    matches: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str, str]] = set()

    for path in [database, *scan_paths]:
        for needle in marker_hits(path):
            add_quarantine_match(
                matches,
                needle=needle,
                source="path",
                location=str(path),
                evidence=path,
                seen=seen,
            )

    for table, candidate_columns in METADATA_SCAN_TABLES.items():
        if not table_exists(connection, table):
            continue
        available_columns = column_names(connection, table)
        for column in candidate_columns:
            if column not in available_columns:
                continue
            for needle in QUARANTINED_RUN_MARKERS:
                for pattern in (f"%{needle}%", f"%{needle.replace('-', '_')}%"):
                    rows = connection.execute(
                        f"""
                        SELECT {quote_identifier(column)} AS value
                        FROM {quote_identifier(table)}
                        WHERE lower(COALESCE(CAST({quote_identifier(column)} AS TEXT), '')) LIKE ?
                        LIMIT 3
                        """,
                        (pattern,),
                    )
                    for row in rows:
                        add_quarantine_match(
                            matches,
                            needle=needle,
                            source="metadata",
                            location=f"{table}.{column}",
                            evidence=row["value"],
                            seen=seen,
                        )

    return [matches[marker] for marker in sorted(matches)]


def freshness_warnings(report: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    for table, counts in report["route_counts"].items():
        stale_routes = counts.get("prefix_counts", {}).get("/foipop/*", 0)
        if stale_routes:
            warnings.append(f"{table} has {stale_routes} stale /foipop/* route(s)")

    if report["site_exports"].get("exists") and report["site_exports"].get("total") == 0:
        warnings.append("foipop_site_exports is empty")
    if report["facet_counts"].get("exists") and report["facet_counts"].get("total") == 0:
        warnings.append("foipop_facet_counts is empty")

    completeness = report["canonical_projection_completeness"]
    if completeness.get("canonical_table_exists") and not completeness.get("complete"):
        warnings.append(
            "canonical/projected record routes are incomplete: "
            f"{completeness['canonical_stable_record_count']} stable record(s), "
            f"{completeness['projected_document_route_count']} projected route(s)"
        )

    optimized = report["public_artifacts"].get("optimized_image_artifacts", {})
    if report["public_artifacts"].get("exists") and optimized.get("total") == 0:
        warnings.append("no AVIF/WebP public artifacts found")

    return warnings


def build_report(
    database: Path,
    *,
    check_db_health: bool = False,
    scan_paths: Sequence[Path] = (),
) -> dict[str, Any]:
    with connect_readonly(database) as connection:
        report: dict[str, Any] = {
            "database": str(database),
            "read_only": True,
            "route_counts": {
                "foipop_search_chunks": route_counts(connection, "foipop_search_chunks"),
                "foipop_site_exports": route_counts(connection, "foipop_site_exports"),
            },
            "search_chunks": {
                **table_status(connection, "foipop_search_chunks"),
                "latest_updated_at": latest_value(connection, "foipop_search_chunks", "updated_at"),
            },
            "site_exports": site_exports_report(connection),
            "canonical_projection_completeness": canonical_projection_completeness(connection),
            "facet_counts": facet_counts_report(connection),
            "page_regions": page_regions_report(connection),
            "public_artifacts": public_artifacts_report(connection),
        }
        if check_db_health:
            report["db_health"] = db_health_report(connection)
        report["quarantine_warnings"] = quarantine_warnings(
            connection,
            database=database,
            scan_paths=scan_paths,
        )
        report["freshness_warnings"] = freshness_warnings(report)
        return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument(
        "--scan-path",
        action="append",
        type=Path,
        default=[],
        help="Path whose name should be checked for quarantined FOI-EXEC run IDs; repeatable.",
    )
    parser.add_argument(
        "--check-db-health",
        action="store_true",
        help="Run read-only SQLite PRAGMA quick_check and size counters.",
    )
    parser.add_argument("--indent", type=int, default=2)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.database = args.database or runtime_paths.canonical_database()
    try:
        report = build_report(
            args.database,
            check_db_health=args.check_db_health,
            scan_paths=args.scan_path,
        )
    except sqlite3.Error as exc:
        print(f"error: could not read SQLite database {args.database}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=args.indent, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
