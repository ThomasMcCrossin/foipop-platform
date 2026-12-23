#!/usr/bin/env python3
"""Import FOIPOP document baseline JSON outputs into the experiment SQLite DB."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import foipop_runtime_paths as runtime_paths


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE_DIR = (
    ROOT
    / "evals"
    / "foipop-baseline-review"
    / "runs"
    / "cobequid-three-doc-baseline-001"
    / "outputs"
)
DEFAULT_SCHEMA = (
    ROOT
    / "evals"
    / "foipop-baseline-review"
    / "schemas"
    / "document_baseline_v1.schema.json"
)
EXPERIMENT_SCHEMA = ROOT / "evals" / "foipop-processing-tools" / "schema.sql"


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def stable_id(prefix: str, *parts: Any) -> str:
    payload = "\x1f".join("" if part is None else str(part) for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected JSON object")
    return data


def validate_baseline(data: dict[str, Any], schema: dict[str, Any] | None) -> None:
    required = {
        "baseline_version",
        "agent_label",
        "asset_id",
        "request_number",
        "controlled_classification",
        "reader_summary",
        "evidence_items",
        "normalization_candidates",
        "page_followups",
        "uncertainties",
    }
    missing = sorted(required - set(data))
    if missing:
        raise ValueError(f"baseline missing required fields: {', '.join(missing)}")
    if schema is None:
        return
    try:
        import jsonschema
    except ImportError:
        return
    jsonschema.validate(data, schema)


def baseline_paths(output_dir: Path, explicit_paths: list[Path]) -> list[Path]:
    if explicit_paths:
        return explicit_paths
    return sorted(output_dir.glob("*.json"))


def import_baselines(
    *,
    database: Path,
    output_dir: Path,
    explicit_paths: list[Path],
    schema_path: Path,
) -> dict[str, Any]:
    schema = load_json(schema_path) if schema_path.exists() else None
    paths = baseline_paths(output_dir, explicit_paths)
    imported_at = utc_now()
    database.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(EXPERIMENT_SCHEMA.read_text(encoding="utf-8"))
        with connection:
            for path in paths:
                data = load_json(path)
                validate_baseline(data, schema)
                review_id = stable_id(
                    "document-baseline-review",
                    data["asset_id"],
                    data["baseline_version"],
                    data["agent_label"],
                )
                connection.execute(
                    """
                    INSERT INTO document_baseline_reviews (
                        review_id, asset_id, request_number, baseline_version,
                        agent_label, output_path, controlled_classification_json,
                        reader_summary, evidence_items_json,
                        normalization_candidates_json, page_followups_json,
                        uncertainties_json, imported_at, raw_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(asset_id, baseline_version, agent_label) DO UPDATE SET
                        output_path = excluded.output_path,
                        controlled_classification_json = excluded.controlled_classification_json,
                        reader_summary = excluded.reader_summary,
                        evidence_items_json = excluded.evidence_items_json,
                        normalization_candidates_json = excluded.normalization_candidates_json,
                        page_followups_json = excluded.page_followups_json,
                        uncertainties_json = excluded.uncertainties_json,
                        imported_at = excluded.imported_at,
                        raw_json = excluded.raw_json
                    """,
                    (
                        review_id,
                        data["asset_id"],
                        data["request_number"],
                        data["baseline_version"],
                        data["agent_label"],
                        str(path),
                        json_text(data["controlled_classification"]),
                        data["reader_summary"],
                        json_text(data["evidence_items"]),
                        json_text(data["normalization_candidates"]),
                        json_text(data["page_followups"]),
                        json_text(data["uncertainties"]),
                        imported_at,
                        json_text(data),
                    ),
                )
    return {
        "database": str(database),
        "imported": len(paths),
        "paths": [str(path) for path in paths],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_BASELINE_DIR)
    parser.add_argument("--baseline-output", action="append", type=Path, default=[])
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.database = args.database or runtime_paths.processing_tools_experiment_database()
    summary = import_baselines(
        database=args.database,
        output_dir=args.output_dir,
        explicit_paths=args.baseline_output,
        schema_path=args.schema,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
