#!/usr/bin/env python3
"""Export compact FOIPOP text artifacts from existing SQLite OCR data."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
import sys
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402


ARTIFACT_ROLES = {
    "record_md": ("record.md", "text/markdown", "record_md", "record_md"),
    "record_txt": ("record.txt", "text/plain", "record_txt", "record_txt"),
    "pages_jsonl": ("pages.jsonl", "application/x-ndjson", "record_json", "record_pages_jsonl"),
}


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def stable_id(prefix: str, *parts: Any) -> str:
    payload = "\x1f".join("" if part is None else str(part) for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def page_id(asset_id: str, page_number: int) -> str:
    return f"foipop-page:{asset_id}:p{page_number:04d}"


def load_asset_ids(path: Path | None) -> list[str]:
    if path is None:
        return []
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if value and not value.startswith("#"):
            ids.append(value)
    return ids


def yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text:
        return '""'
    return json.dumps(text, ensure_ascii=False)


def compact_whitespace(value: str | None) -> str:
    return " ".join((value or "").split())


def warning_for_page(page: dict[str, Any], text: str) -> list[str]:
    warnings: list[str] = []
    if page.get("text_source") == "ocr":
        warnings.append("ocr_text")
    if page.get("needs_vision_pass"):
        warnings.append("vision_needed")
    if page.get("render_failed"):
        warnings.append("render_failed")
    if not text.strip():
        warnings.append("no_page_text")
    mean_conf = page.get("mean_conf")
    if isinstance(mean_conf, (int, float)) and mean_conf > 0 and mean_conf < 60:
        warnings.append("hard_low_mean_confidence")
    low_conf_fraction = page.get("low_conf_fraction")
    if isinstance(low_conf_fraction, (int, float)) and low_conf_fraction >= 0.30:
        warnings.append("hard_high_low_conf_fraction")
    word_count = page.get("word_count") or 0
    if word_count == 0 and not page.get("render_failed"):
        warnings.append("hard_zero_word_scan")
    if 1 <= word_count <= 8 and (page.get("has_images") or page.get("has_figure")):
        warnings.append("hard_tiny_text_visual_page")
    if "figure_dominant_low_text" in (page.get("vision_reasons") or []):
        warnings.append("hard_figure_dominant")
    return sorted(set(warnings))


def document_warnings(package: dict[str, Any], pages: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    if (package.get("ocr_status") or "pending") != "complete":
        warnings.append("ocr_not_available")
    if not pages:
        warnings.append("no_pages_exported")
    if package.get("needs_vision_pass"):
        warnings.append("document_has_vision_needed_pages")
    if package.get("pages_needing_vision"):
        warnings.append("document_has_pages_needing_vision")
    return sorted(set(warnings))


def best_text_for_page(page: dict[str, Any], text_rows: list[dict[str, Any]]) -> tuple[str, str]:
    if text_rows:
        row = sorted(text_rows, key=lambda item: str(item.get("text_source") or ""))[0]
        return str(row.get("text") or ""), str(row.get("text_source") or "unknown")
    return str(page.get("text") or ""), str(page.get("text_source") or "unknown")


def load_packages(
    connection: sqlite3.Connection,
    *,
    asset_ids: list[str],
    limit: int | None,
) -> list[dict[str, Any]]:
    connection.row_factory = sqlite3.Row
    if asset_ids:
        placeholders = ",".join("?" for _ in asset_ids)
        rows = connection.execute(
            f"""
            SELECT *
            FROM foipop_packages
            WHERE asset_id IN ({placeholders})
            ORDER BY publication_date, request_number, asset_id
            """,
            asset_ids,
        )
    else:
        sql = """
            SELECT *
            FROM foipop_packages
            ORDER BY publication_date, request_number, asset_id
        """
        if limit is not None:
            sql += " LIMIT ?"
            rows = connection.execute(sql, (limit,))
        else:
            rows = connection.execute(sql)
    packages = [dict(row) for row in rows]
    if asset_ids:
        order = {asset_id: index for index, asset_id in enumerate(asset_ids)}
        packages.sort(key=lambda row: order.get(row["asset_id"], len(order)))
        if limit is not None:
            packages = packages[:limit]
    return packages


def load_pages(connection: sqlite3.Connection, asset_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT *
        FROM foipop_pages
        WHERE asset_id = ?
        ORDER BY page_number
        """,
        (asset_id,),
    )
    pages: list[dict[str, Any]] = []
    for row in rows:
        page = dict(row)
        page["vision_reasons"] = parse_json(page.get("vision_reasons_json"), [])
        pages.append(page)
    return pages


def load_page_texts(connection: sqlite3.Connection, asset_id: str) -> dict[str, list[dict[str, Any]]]:
    rows = connection.execute(
        """
        SELECT page_text_id, page_id, asset_id, page_number, text_source, text,
               engine, model, confidence, review_status,
               provenance_json
        FROM foipop_page_texts
        WHERE asset_id = ?
        ORDER BY page_number, text_source
        """,
        (asset_id,),
    )
    by_page: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        by_page.setdefault(item["page_id"], []).append(item)
    return by_page


def load_page_regions(connection: sqlite3.Connection, asset_id: str) -> dict[str, list[dict[str, Any]]]:
    rows = connection.execute(
        """
        SELECT
            region_id, page_id, asset_id, page_number, region_type, bbox_json,
            text, description, extraction_source, model, confidence,
            review_status, raw_json
        FROM foipop_page_regions
        WHERE asset_id = ?
        ORDER BY page_number, region_type, region_id
        """,
        (asset_id,),
    )
    by_page: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        item["bbox"] = parse_json(item.get("bbox_json"), None)
        item["raw"] = parse_json(item.get("raw_json"), {})
        by_page.setdefault(item["page_id"], []).append(item)
    return by_page


def markdown_export(
    package: dict[str, Any],
    pages: list[dict[str, Any]],
    page_rows: list[dict[str, Any]],
) -> str:
    doc_warnings = document_warnings(package, pages)
    front_matter = {
        "asset_id": package.get("asset_id"),
        "request_number": package.get("request_number"),
        "title": package.get("title"),
        "decision_maker": package.get("decision_maker"),
        "source_type": package.get("source_type"),
        "domain_category": package.get("domain_category"),
        "date_complete_received": package.get("date_complete_received"),
        "date_closed": package.get("date_closed"),
        "publication_date": package.get("publication_date"),
        "catalog_permalink": package.get("catalog_permalink"),
        "source_url": package.get("source_url"),
        "download_url": package.get("download_url"),
        "page_count": package.get("page_count"),
        "mean_ocr_confidence": package.get("mean_ocr_confidence"),
        "needs_vision_pass": bool(package.get("needs_vision_pass")),
        "pages_needing_vision": package.get("pages_needing_vision"),
        "ocr_status": package.get("ocr_status"),
        "export_warnings": doc_warnings,
    }
    lines = ["---"]
    for key, value in front_matter.items():
        if isinstance(value, list):
            lines.append(f"{key}:")
            if value:
                for item in value:
                    lines.append(f"  - {yaml_scalar(item)}")
            else:
                lines.append("  []")
        else:
            lines.append(f"{key}: {yaml_scalar(value)}")
    lines.extend(["---", "", f"# {package.get('title') or package.get('request_number') or package['asset_id']}", ""])
    if package.get("description"):
        lines.extend([compact_whitespace(package.get("description")), ""])
    if package.get("inventory_summary") and package.get("inventory_summary") != package.get("description"):
        lines.extend(["## Inventory Summary", "", compact_whitespace(package.get("inventory_summary")), ""])
    if doc_warnings:
        lines.extend(["## Export Warnings", ""])
        for warning in doc_warnings:
            lines.append(f"- `{warning}`")
        lines.append("")
    if not page_rows:
        lines.extend([
            "## Pages",
            "",
            "No page text has been imported for this package yet.",
            "",
        ])
        return "\n".join(lines).rstrip() + "\n"

    lines.extend(["## Pages", ""])
    for row in page_rows:
        lines.extend([
            f"### Page {int(row['page_number']):04d}",
            "",
            f"- Page ID: `{row['page_id']}`",
            f"- Text source: `{row['text_source']}`",
            f"- OCR confidence: `{row.get('mean_conf')}`",
            f"- Low-confidence fraction: `{row.get('low_conf_fraction')}`",
            f"- Images: `{row.get('image_count')}`; figures: `{row.get('figure_count')}`",
            f"- Render failed: `{str(bool(row.get('render_failed'))).lower()}`",
            f"- Needs vision: `{str(bool(row.get('needs_vision_pass'))).lower()}`",
        ])
        if row.get("vision_reasons"):
            lines.append(f"- Vision reasons: `{', '.join(row['vision_reasons'])}`")
        if row.get("page_image_uri"):
            lines.append(f"- Page image URI: `{row['page_image_uri']}`")
        if row.get("export_warnings"):
            lines.append(f"- Export warnings: `{', '.join(row['export_warnings'])}`")
        lines.extend(["", "```text", row.get("text") or "", "```", ""])
    return "\n".join(lines).rstrip() + "\n"


def txt_export(package: dict[str, Any], page_rows: list[dict[str, Any]]) -> str:
    lines = [
        f"asset_id: {package['asset_id']}",
        f"request_number: {package.get('request_number') or ''}",
        f"title: {package.get('title') or ''}",
        f"decision_maker: {package.get('decision_maker') or ''}",
        f"ocr_status: {package.get('ocr_status') or ''}",
        "",
    ]
    if not page_rows:
        lines.extend(["===== NO PAGE TEXT EXPORTED =====", ""])
        return "\n".join(lines).rstrip() + "\n"
    for row in page_rows:
        lines.append(
            "===== PAGE "
            f"{int(row['page_number']):04d} | page_id={row['page_id']} | "
            f"source={row['text_source']} | "
            f"warnings={','.join(row.get('export_warnings') or [])} ====="
        )
        lines.append(row.get("text") or "")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_page_rows(
    pages: list[dict[str, Any]],
    texts_by_page: dict[str, list[dict[str, Any]]],
    regions_by_page: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in pages:
        text, selected_source = best_text_for_page(
            page,
            texts_by_page.get(page["page_id"], []),
        )
        page_row = {
            "asset_id": page["asset_id"],
            "page_id": page["page_id"],
            "page_number": int(page["page_number"]),
            "text_source": selected_source,
            "char_count": page.get("char_count"),
            "word_count": page.get("word_count"),
            "mean_conf": page.get("mean_conf"),
            "low_conf_word_count": page.get("low_conf_word_count"),
            "low_conf_fraction": page.get("low_conf_fraction"),
            "has_images": bool(page.get("has_images")),
            "image_count": page.get("image_count"),
            "has_figure": bool(page.get("has_figure")),
            "figure_count": page.get("figure_count"),
            "render_failed": bool(page.get("render_failed")),
            "needs_vision_pass": bool(page.get("needs_vision_pass")),
            "vision_reasons": page.get("vision_reasons") or [],
            "page_image_uri": page.get("page_image_uri"),
            "regions": regions_by_page.get(page["page_id"], []),
            "text": text,
            "text_sha256": sha256_text(text),
        }
        page_row["export_warnings"] = warning_for_page(page_row, text)
        rows.append(page_row)
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )


def write_artifacts(
    *,
    output_root: Path,
    package: dict[str, Any],
    pages: list[dict[str, Any]],
    page_rows: list[dict[str, Any]],
    force: bool,
) -> dict[str, dict[str, Any]]:
    asset_id = package["asset_id"]
    record_dir = output_root / "records" / asset_id
    record_dir.mkdir(parents=True, exist_ok=True)
    content = {
        "record_md": markdown_export(package, pages, page_rows),
        "record_txt": txt_export(package, page_rows),
    }
    outputs: dict[str, dict[str, Any]] = {}
    for role, (filename, content_type, export_type, artifact_role) in ARTIFACT_ROLES.items():
        path = record_dir / filename
        if role == "pages_jsonl":
            if force or not path.exists():
                write_jsonl(path, page_rows)
        elif force or not path.exists():
            path.write_text(content[role], encoding="utf-8")
        outputs[role] = {
            "path": str(path),
            "content_type": content_type,
            "export_type": export_type,
            "artifact_role": artifact_role,
            "byte_size": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    return outputs


def update_db_artifacts(
    connection: sqlite3.Connection,
    *,
    package: dict[str, Any],
    outputs: dict[str, dict[str, Any]],
    generated_at: str,
) -> None:
    asset_id = package["asset_id"]
    request_number = package.get("request_number")
    for role, output in outputs.items():
        object_id = f"foipop-public-artifact:{asset_id}:{role}"
        metadata = {
            "asset_id": asset_id,
            "request_number": request_number,
            "artifact_role": output["artifact_role"],
            "future_r2_key": f"foipop/generated-text/records/{asset_id}/{Path(output['path']).name}",
        }
        connection.execute(
            """
            INSERT INTO foipop_public_artifacts (
                object_id, storage_provider, object_key, content_type,
                byte_size, sha256, source_url, created_at, metadata_json
            )
            VALUES (?, 'local_cache', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(object_id) DO UPDATE SET
                object_key = excluded.object_key,
                content_type = excluded.content_type,
                byte_size = excluded.byte_size,
                sha256 = excluded.sha256,
                source_url = excluded.source_url,
                metadata_json = excluded.metadata_json
            """,
            (
                object_id,
                output["path"],
                output["content_type"],
                output["byte_size"],
                output["sha256"],
                output["path"],
                generated_at,
                json_text(metadata),
            ),
        )
        if role == "record_md":
            route = f"/records/{asset_id}.md"
        elif role == "record_txt":
            route = f"/records/{asset_id}.txt"
        else:
            route = f"/records/{asset_id}/pages.jsonl"
        connection.execute(
            """
            INSERT INTO foipop_site_exports (
                site_export_id, export_type, route, artifact_id,
                generated_at, sha256, raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(site_export_id) DO UPDATE SET
                export_type = excluded.export_type,
                route = excluded.route,
                artifact_id = excluded.artifact_id,
                generated_at = excluded.generated_at,
                sha256 = excluded.sha256,
                raw_json = excluded.raw_json
            """,
            (
                f"foipop-site-export:{asset_id}:{role}",
                output["export_type"],
                route,
                object_id,
                generated_at,
                output["sha256"],
                json_text({"asset_id": asset_id, "request_number": request_number, "role": role}),
            ),
        )


def manifest_row(
    *,
    package: dict[str, Any],
    pages: list[dict[str, Any]],
    page_rows: list[dict[str, Any]],
    outputs: dict[str, dict[str, Any]],
    generated_at: str,
) -> dict[str, Any]:
    return {
        "asset_id": package["asset_id"],
        "request_number": package.get("request_number"),
        "title": package.get("title"),
        "decision_maker": package.get("decision_maker"),
        "ocr_status": package.get("ocr_status"),
        "page_count": package.get("page_count"),
        "exported_page_count": len(page_rows),
        "needs_vision_pass": bool(package.get("needs_vision_pass")),
        "pages_needing_vision": package.get("pages_needing_vision") or 0,
        "export_warnings": document_warnings(package, pages),
        "outputs": outputs,
        "generated_at": generated_at,
    }


def export_text_artifacts(
    *,
    database: Path,
    output_root: Path,
    asset_ids: list[str],
    asset_ids_file: Path | None,
    limit: int | None,
    manifest: Path | None,
    no_db_update: bool,
    force: bool,
) -> dict[str, int]:
    requested_asset_ids = [*asset_ids, *load_asset_ids(asset_ids_file)]
    seen: set[str] = set()
    requested_asset_ids = [
        asset_id for asset_id in requested_asset_ids
        if not (asset_id in seen or seen.add(asset_id))
    ]
    generated_at = utc_now()
    output_root.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest or output_root / "manifest.jsonl"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        packages = load_packages(connection, asset_ids=requested_asset_ids, limit=limit)
        with connection:
            for package in packages:
                pages = load_pages(connection, package["asset_id"])
                texts_by_page = load_page_texts(connection, package["asset_id"])
                regions_by_page = load_page_regions(connection, package["asset_id"])
                page_rows = build_page_rows(pages, texts_by_page, regions_by_page)
                outputs = write_artifacts(
                    output_root=output_root,
                    package=package,
                    pages=pages,
                    page_rows=page_rows,
                    force=force,
                )
                if not no_db_update:
                    update_db_artifacts(
                        connection,
                        package=package,
                        outputs=outputs,
                        generated_at=generated_at,
                    )
                rows.append(
                    manifest_row(
                        package=package,
                        pages=pages,
                        page_rows=page_rows,
                        outputs=outputs,
                        generated_at=generated_at,
                    )
                )
            if no_db_update:
                connection.rollback()

    write_jsonl(manifest_path, rows)
    return {
        "packages_seen": len(rows),
        "pages_exported": sum(int(row["exported_page_count"]) for row in rows),
        "documents_with_warnings": sum(1 for row in rows if row["export_warnings"]),
        "artifacts_written": len(rows) * len(ARTIFACT_ROLES),
        "db_updated": 0 if no_db_update else 1,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--asset-id", action="append", default=[])
    parser.add_argument("--asset-ids-file", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--no-db-update", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.database = args.database or runtime_paths.canonical_database()
    args.output_root = args.output_root or runtime_paths.corpus_root() / "generated-text"
    counts = export_text_artifacts(
        database=args.database,
        output_root=args.output_root,
        asset_ids=args.asset_id,
        asset_ids_file=args.asset_ids_file,
        limit=args.limit,
        manifest=args.manifest,
        no_db_update=args.no_db_update,
        force=args.force,
    )
    print(json.dumps(counts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
