#!/usr/bin/env python3
"""Read-only corpus audit for badge and redaction honesty (#152, #162).

Opens the canonical SQLite strictly ``?mode=ro`` and writes a JSON summary plus a
JSONL cleanup manifest (fabricated redaction regions and pages that need
``prefer_scan_default``) for the corpus-rescue lane to stage. It never writes SQLite.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_badge_honesty as bh  # noqa: E402
import foipop_runtime_paths as runtime_paths  # noqa: E402


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def redaction_facts(raw_json: str | None) -> dict:
    try:
        raw = json.loads(raw_json or "{}")
    except json.JSONDecodeError:
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    codes = raw.get("codes") or raw.get("exemption_codes") or []
    return {
        "redaction_kind": raw.get("kind") or raw.get("redaction_kind"),
        "codes": codes if isinstance(codes, list) else [codes],
        "visible_marker_text": str(raw.get("visible_marker_text") or ""),
        "bbox": raw.get("bbox"),
    }


def audit(conn: sqlite3.Connection, manifest, limit: int | None = None, verdicts=None) -> dict:
    regions: dict[str, list[tuple[str, dict]]] = {}
    for row in conn.execute(
        "SELECT region_id, page_id, raw_json FROM foipop_page_regions WHERE region_type='redaction'"
        " AND COALESCE(review_status, '') NOT IN ('rejected', 'superseded')"
    ):
        regions.setdefault(row["page_id"], []).append((row["region_id"], redaction_facts(row["raw_json"])))

    warnings: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    page_columns = {col[1] for col in conn.execute("PRAGMA table_info(foipop_pages)")}
    mean_conf_sql = "p.mean_conf" if "mean_conf" in page_columns else "NULL AS mean_conf"
    low_conf_sql = (
        "p.low_conf_fraction" if "low_conf_fraction" in page_columns else "NULL AS low_conf_fraction"
    )
    sql = (
        "SELECT p.page_id, p.asset_id, p.page_number, p.text_source, p.has_images, p.has_figure,"
        f" p.needs_vision_pass, {mean_conf_sql}, {low_conf_sql},"
        " COALESCE(NULLIF(p.text, ''), t.text) AS text"
        " FROM foipop_pages p LEFT JOIN foipop_page_texts t"
        " ON t.page_id = p.page_id AND t.text_source = p.text_source"
        " GROUP BY p.page_id"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    for row in conn.execute(sql):
        page_regions = regions.get(row["page_id"], [])
        result = bh.assess_page(
            row["text"],
            text_source=row["text_source"],
            redactions=[facts for _, facts in page_regions],
            has_images=row["has_images"],
            has_figure=row["has_figure"],
            needs_vision_pass=row["needs_vision_pass"],
            mean_conf=row["mean_conf"],
            low_conf_fraction=row["low_conf_fraction"],
        )
        totals["pages"] += 1
        totals["earns_top_badge"] += result["earns_top_badge"]
        totals["prefer_scan_default"] += result["prefer_scan_default"]
        totals["capped"] += not result["earns_top_badge"]
        warnings.update(result["warnings"])
        fabricated = [
            rid
            for rid, facts in page_regions
            if bh.fabricated_redaction(
                facts, page_text=row["text"], page_redaction_count=len(page_regions)
            )
        ]
        totals["fabricated_redaction_regions"] += len(fabricated)
        totals["redaction_regions"] += len(page_regions)
        if verdicts is not None:
            # One compact row per page: the caps a non-Python renderer must apply (#152 W2-C).
            verdicts.write(
                json.dumps(
                    [
                        row["asset_id"],
                        row["page_number"],
                        result["ocr_quality_cap"],
                        result["confidence_cap"],
                        result["review_status_cap"],
                        result["prefer_scan_default"],
                        result["quality_note"],
                        result["warnings"],
                        fabricated,
                    ],
                    separators=(",", ":"),
                )
                + "\n"
            )
        if fabricated or result["prefer_scan_default"] or result["quality_note"]:
            manifest.write(
                json.dumps(
                    {
                        "page_id": row["page_id"],
                        "asset_id": row["asset_id"],
                        "page_number": row["page_number"],
                        "warnings": result["warnings"],
                        "fabricated_redaction_region_ids": fabricated,
                        "prefer_scan_default": result["prefer_scan_default"],
                        "quality_note": result["quality_note"],
                        "detector_version": bh.VERSION,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
    return {"version": bh.VERSION, "totals": dict(totals), "warnings": dict(sorted(warnings.items()))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--verdicts",
        action="store_true",
        help="Also write badge-honesty-verdicts.jsonl: one row per page "
        "[asset_id, page_number, ocr_quality_cap, confidence_cap, review_status_cap, "
        "prefer_scan_default, quality_note, warnings, fabricated_region_ids].",
    )
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.database = args.database or runtime_paths.canonical_database()
    conn = connect_ro(args.database)
    try:
        verdicts = (args.output_dir / "badge-honesty-verdicts.jsonl").open("w") if args.verdicts else None
        try:
            with (args.output_dir / "badge-honesty-cleanup-manifest.jsonl").open("w") as manifest:
                summary = audit(conn, manifest, args.limit, verdicts)
        finally:
            if verdicts is not None:
                verdicts.close()
    finally:
        conn.close()
    (args.output_dir / "badge-honesty-summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
