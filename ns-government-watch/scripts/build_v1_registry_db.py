#!/usr/bin/env python3
"""Build the NS Government Watch v1 registry SQLite database."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT / "schema" / "v1_sqlite.sql"
DEFAULT_REGISTRY = ROOT / "data" / "source_endpoints.json"
DEFAULT_OUTPUT = ROOT / "data" / "ns-government-watch-v1.sqlite"


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def load_registry(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        registry = json.load(handle)

    authority_ids = {row["authority_id"] for row in registry.get("authorities", [])}
    endpoint_ids: set[str] = set()
    for endpoint in registry.get("endpoints", []):
        endpoint_id = endpoint["endpoint_id"]
        if endpoint_id in endpoint_ids:
            raise ValueError(f"duplicate endpoint_id: {endpoint_id}")
        endpoint_ids.add(endpoint_id)
        authority_id = endpoint["authority_id"]
        if authority_id not in authority_ids:
            raise ValueError(f"endpoint {endpoint_id} references unknown authority {authority_id}")

    return registry


def create_schema(connection: sqlite3.Connection, schema_path: Path) -> None:
    connection.executescript(schema_path.read_text(encoding="utf-8"))


def insert_authorities(connection: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        connection.execute(
            """
            INSERT INTO source_authorities (
                authority_id, name, jurisdiction, base_url, reliability_class,
                notes, raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["authority_id"],
                row["name"],
                row["jurisdiction"],
                row["base_url"],
                row["reliability_class"],
                row.get("notes", ""),
                json_text(row),
            ),
        )


def insert_endpoints(connection: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        connection.execute(
            """
            INSERT INTO source_endpoints (
                endpoint_id, authority_id, title, url, source_family,
                endpoint_type, acquisition_method, tool, parser_target,
                scraper_required, priority, phase, cadence, primary_keys_json,
                emits_json, artifacts_json, access_notes, robots_notes, raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["endpoint_id"],
                row["authority_id"],
                row["title"],
                row["url"],
                row["source_family"],
                row["endpoint_type"],
                row["acquisition_method"],
                row["tool"],
                row["parser_target"],
                1 if row["scraper_required"] else 0,
                int(row["priority"]),
                int(row["phase"]),
                row["cadence"],
                json_text(row.get("primary_keys", [])),
                json_text(row.get("emits", [])),
                json_text(row.get("artifacts", [])),
                row.get("access_notes", ""),
                row.get("robots_notes", ""),
                json_text(row),
            ),
        )


def build_database(schema_path: Path, registry_path: Path, output_path: Path) -> dict[str, int]:
    registry = load_registry(registry_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    with sqlite3.connect(output_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        create_schema(connection, schema_path)
        insert_authorities(connection, registry.get("authorities", []))
        insert_endpoints(connection, registry.get("endpoints", []))
        connection.commit()

        tables = ["source_authorities", "source_endpoints"]
        counts = {
            table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in tables
        }
        counts["phase_1_endpoints"] = int(
            connection.execute("SELECT COUNT(*) FROM source_endpoints WHERE phase = 1").fetchone()[0]
        )
        counts["scraper_required"] = int(
            connection.execute(
                "SELECT COUNT(*) FROM source_endpoints WHERE scraper_required = 1"
            ).fetchone()[0]
        )
        return counts


def main_from_args(args: argparse.Namespace) -> int:
    counts = build_database(Path(args.schema), Path(args.registry), Path(args.output))
    for table, count in counts.items():
        print(f"{table}: {count}")
    print(f"wrote: {Path(args.output)}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", default=DEFAULT_SCHEMA.as_posix())
    parser.add_argument("--registry", default=DEFAULT_REGISTRY.as_posix())
    parser.add_argument("--output", default=DEFAULT_OUTPUT.as_posix())
    return parser.parse_args()


def main() -> int:
    return main_from_args(parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
