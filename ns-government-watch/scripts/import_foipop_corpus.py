#!/usr/bin/env python3
"""Import the local FOIPOP corpus artifact cache into v1 SQLite tables."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable


sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def reject_retired_fields(row: dict[str, Any], row_label: str) -> None:
    for key in row:
        compact = "".join(character for character in str(key).casefold() if character.isalnum())
        if "quote" in compact and "safe" in compact:
            raise ValueError(f"{row_label}: retired field is not accepted: {key}")


def load_ndjson(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                row = json.loads(stripped)
                if not isinstance(row, dict):
                    raise ValueError(f"{path}:{line_number}: expected object")
                reject_retired_fields(row, f"{path}:{line_number}")
                rows.append(row)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_number}: invalid JSON") from exc
    return rows


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    row = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(row, dict):
        reject_retired_fields(row, str(path))
    return row


def bool_int(value: Any) -> int | None:
    if value is None:
        return None
    return 1 if bool(value) else 0


def count_value(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        return value
    if isinstance(value, (list, tuple, set, dict)):
        return len(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def page_id(asset_id: str, page_number: int) -> str:
    return f"foipop-page:{asset_id}:p{page_number:04d}"


def split_page_text(text_path: Path) -> dict[int, str]:
    if not text_path.exists():
        return {}
    raw = text_path.read_text(encoding="utf-8", errors="replace")
    chunks = raw.split("\f")
    pages: dict[int, str] = {}
    for index, chunk in enumerate(chunks, start=1):
        lines = chunk.splitlines()
        if index == 1:
            lines = [line for line in lines if not line.startswith("#")]
        cleaned = "\n".join(lines).strip()
        if cleaned:
            pages[index] = cleaned
    return pages


def iter_primary_ocr_jsons(ocr_dir: Path) -> Iterable[Path]:
    if not ocr_dir.exists():
        return []
    return sorted(path for path in ocr_dir.glob("*.json") if not path.name.endswith(".lowconf.json"))


def source_url_for(catalog_row: dict[str, Any], download_row: dict[str, Any] | None) -> str | None:
    return (
        catalog_row.get("permalink")
        or catalog_row.get("link")
        or (download_row or {}).get("final_url")
        or catalog_row.get("download_url")
    )


def import_packages(connection: sqlite3.Connection, corpus_root: Path) -> dict[str, int]:
    catalog = load_ndjson(corpus_root / "catalog.ndjson")
    inventory = load_ndjson(corpus_root / "inventory.ndjson")
    downloads = load_ndjson(corpus_root / "downloads.ndjson")

    inventory_by_request = {
        row.get("request_number"): row for row in inventory if row.get("request_number")
    }
    download_by_asset = {row.get("asset_id"): row for row in downloads if row.get("asset_id")}

    inserted = 0
    for row in catalog:
        asset_id = row.get("asset_id")
        if not asset_id:
            continue
        inv = inventory_by_request.get(row.get("request_number")) or {}
        download = download_by_asset.get(asset_id) or {}
        local_pdf = download.get("local_path") or str(corpus_root / "pdfs" / f"{asset_id}.pdf")
        title = row.get("name") or row.get("request_number") or asset_id
        summary = inv.get("summary")
        description = row.get("description")
        connection.execute(
            """
            INSERT INTO foipop_packages (
                asset_id, request_number, decision_maker, source_type,
                domain_category, title, description, inventory_summary,
                date_complete_received, date_closed, publication_date,
                catalog_permalink, source_url, download_url, local_pdf_uri,
                pdf_sha256, pdf_byte_size, download_status, metadata_json,
                raw_json
            )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(asset_id) DO UPDATE SET
                request_number = excluded.request_number,
                decision_maker = excluded.decision_maker,
                source_type = excluded.source_type,
                domain_category = excluded.domain_category,
                title = excluded.title,
                description = excluded.description,
                inventory_summary = excluded.inventory_summary,
                date_complete_received = excluded.date_complete_received,
                date_closed = excluded.date_closed,
                publication_date = excluded.publication_date,
                catalog_permalink = excluded.catalog_permalink,
                source_url = excluded.source_url,
                download_url = excluded.download_url,
                local_pdf_uri = excluded.local_pdf_uri,
                pdf_sha256 = excluded.pdf_sha256,
                pdf_byte_size = excluded.pdf_byte_size,
                download_status = excluded.download_status,
                metadata_json = excluded.metadata_json,
                raw_json = excluded.raw_json
            """,
            (
                asset_id,
                row.get("request_number"),
                row.get("decision_maker") or inv.get("decision_maker"),
                row.get("source_type") or inv.get("source_type"),
                row.get("domain_category"),
                title,
                description,
                summary,
                row.get("date_complete_received") or inv.get("date_complete_received"),
                row.get("date_closed") or inv.get("date_closed"),
                row.get("publication_date") or inv.get("date_published"),
                row.get("permalink") or inv.get("published_package_url"),
                source_url_for(row, download),
                row.get("download_url") or inv.get("direct_download_url"),
                local_pdf,
                download.get("sha256"),
                download.get("byte_size"),
                download.get("download_status"),
                json_text({"catalog": row, "inventory": inv, "download": download}),
                json_text({
                    "asset_id": asset_id,
                    "request_number": row.get("request_number"),
                    "name": row.get("name"),
                    "permalink": row.get("permalink"),
                    "download_url": row.get("download_url"),
                }),
            ),
        )
        inserted += 1
    return {"packages": inserted}


def import_ocr(connection: sqlite3.Connection, corpus_root: Path, *, limit: int | None = None) -> dict[str, int]:
    ocr_dir = corpus_root / "ocr"
    ocr_files = list(iter_primary_ocr_jsons(ocr_dir))
    if limit is not None:
        ocr_files = ocr_files[:limit]

    package_updates = 0
    pages_inserted = 0
    page_texts_inserted = 0
    for ocr_path in ocr_files:
        data = load_json(ocr_path)
        asset_id = data.get("asset_id") or ocr_path.stem
        page_text = split_page_text(ocr_dir / f"{asset_id}.txt")
        connection.execute(
            """
            UPDATE foipop_packages
            SET
                ocr_status = 'complete',
                ocr_engine = ?,
                ocr_at = ?,
                page_count = ?,
                mean_ocr_confidence = ?,
                has_figures = ?,
                needs_vision_pass = ?,
                pages_needing_vision = ?,
                metadata_json = json_patch(
                    COALESCE(metadata_json, '{}'),
                    json_object('ocr', json(?))
                )
            WHERE asset_id = ?
            """,
            (
                data.get("ocr_engine"),
                data.get("ocr_at"),
                count_value(data.get("page_count")) or count_value(data.get("pages_total")),
                data.get("mean_ocr_confidence"),
                bool_int(data.get("has_figures")),
                bool_int(data.get("needs_vision_pass")),
                count_value(data.get("pages_needing_vision")),
                json_text({
                    "ocr_engine": data.get("ocr_engine"),
                    "ocr_at": data.get("ocr_at"),
                    "page_count": count_value(data.get("page_count")) or count_value(data.get("pages_total")),
                    "mean_ocr_confidence": data.get("mean_ocr_confidence"),
                    "has_figures": data.get("has_figures"),
                    "needs_vision_pass": data.get("needs_vision_pass"),
                    "pages_needing_vision": count_value(data.get("pages_needing_vision")),
                }),
                asset_id,
            ),
        )
        package_updates += 1

        for page in data.get("pages") or []:
            page_number = int(page["page"])
            current_page_id = page_id(asset_id, page_number)
            image_path = ocr_dir / "pages" / asset_id / f"p{page_number:04d}.png"
            connection.execute(
                """
                    INSERT INTO foipop_pages (
                    page_id, asset_id, page_number, text, text_source,
                    char_count, word_count, mean_conf, low_conf_word_count,
                    low_conf_fraction, has_images, image_count, has_figure,
                    figure_count, render_failed, needs_vision_pass,
                    vision_reasons_json, page_image_uri, raw_json
                )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id, page_number) DO UPDATE SET
                    text = excluded.text,
                    text_source = excluded.text_source,
                    char_count = excluded.char_count,
                    word_count = excluded.word_count,
                    mean_conf = excluded.mean_conf,
                    low_conf_word_count = excluded.low_conf_word_count,
                    low_conf_fraction = excluded.low_conf_fraction,
                    has_images = excluded.has_images,
                    image_count = excluded.image_count,
                    has_figure = excluded.has_figure,
                    figure_count = excluded.figure_count,
                    render_failed = excluded.render_failed,
                    needs_vision_pass = excluded.needs_vision_pass,
                    vision_reasons_json = excluded.vision_reasons_json,
                    page_image_uri = excluded.page_image_uri,
                    raw_json = excluded.raw_json
                """,
                (
                    current_page_id,
                    asset_id,
                    page_number,
                    page_text.get(page_number),
                    page.get("source"),
                    page.get("char_count"),
                    page.get("word_count"),
                    page.get("mean_conf"),
                    page.get("low_conf_word_count"),
                    page.get("low_conf_fraction"),
                    bool_int(page.get("has_images")),
                    page.get("image_count"),
                    bool_int(page.get("has_figure")),
                    page.get("figure_count"),
                    1 if page.get("render_failed") else 0,
                    1 if page.get("needs_vision_pass") else 0,
                    json_text(page.get("vision_reasons", [])),
                    str(image_path) if image_path.exists() else None,
                    json_text({
                        "page": page_number,
                        "source": page.get("source"),
                        "char_count": page.get("char_count"),
                        "word_count": page.get("word_count"),
                        "mean_conf": page.get("mean_conf"),
                        "low_conf_word_count": page.get("low_conf_word_count"),
                        "low_conf_fraction": page.get("low_conf_fraction"),
                        "has_images": page.get("has_images"),
                        "image_count": page.get("image_count"),
                        "has_figure": page.get("has_figure"),
                        "figure_count": page.get("figure_count"),
                        "render_failed": page.get("render_failed"),
                        "needs_vision_pass": page.get("needs_vision_pass"),
                        "vision_reasons": page.get("vision_reasons", []),
                    }),
                ),
            )
            pages_inserted += 1

            text = page_text.get(page_number)
            if text:
                connection.execute(
                    """
                        INSERT INTO foipop_page_texts (
                        page_text_id, page_id, asset_id, page_number, text_source,
                        text, engine, confidence, provenance_json, raw_json
                    )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(page_id, text_source) DO UPDATE SET
                        text = excluded.text,
                        engine = excluded.engine,
                        confidence = excluded.confidence,
                        provenance_json = excluded.provenance_json,
                        raw_json = excluded.raw_json
                    """,
                    (
                        f"foipop-page-text:{asset_id}:p{page_number:04d}:{page.get('source') or 'mixed'}",
                        current_page_id,
                        asset_id,
                        page_number,
                        str(page.get("source") or "mixed"),
                        text,
                        data.get("ocr_engine"),
                        page.get("mean_conf"),
                        json_text({
                            "mixed_text_file": str(ocr_dir / f"{asset_id}.txt"),
                            "ocr_json": str(ocr_path),
                        }),
                        json_text({
                            "page": page_number,
                            "source": page.get("source"),
                            "mean_conf": page.get("mean_conf"),
                        }),
                    ),
                )
                page_texts_inserted += 1

    return {"ocr_packages": package_updates, "pages": pages_inserted, "page_texts": page_texts_inserted}


def import_corpus(database: Path, corpus_root: Path, *, ocr_limit: int | None = None) -> dict[str, int]:
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            counts = import_packages(connection, corpus_root)
            counts.update(import_ocr(connection, corpus_root, limit=ocr_limit))
        return counts


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--corpus-root")
    parser.add_argument("--ocr-limit", type=int, default=None, help="Import only the first N OCR JSON files.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.corpus_root = args.corpus_root or runtime_paths.corpus_root()
    counts = import_corpus(Path(args.database or runtime_paths.canonical_database()), Path(args.corpus_root), ocr_limit=args.ocr_limit)
    for key, value in counts.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
