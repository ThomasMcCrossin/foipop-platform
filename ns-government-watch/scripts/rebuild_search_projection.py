#!/usr/bin/env python3
"""Rebuild public search projection rows for NS Government Watch v1 SQLite."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402


SEARCHABLE_SCRAPER_RECORD_TYPES = {
    "agreement_followup_candidate",
    "commencement_candidate",
    "consolidated_regulation",
    "corp_document",
    "corp_site_page",
    "document_text_artifact",
    "external_public_statement",
    "exemption_rule",
    "financial_line_item",
    "financial_statement_document",
    "financial_statement_summary",
    "foipop_document",
    "foipop_index",
    "foipop_package",
    "foipop_request",
    "foipop_text_span",
    "gazette_pdf_document",
    "government_release",
    "jurisdiction_context_document",
    "legal_case",
    "legal_case_document",
    "legal_case_text_span",
    "legislative_history_summary",
    "legislative_text_hit",
    "oic_corpus_index",
    "oic_corpus_match",
    "oic_instrument",
    "operator_api_capture",
    "operator_account_profile",
    "operator_fare_rule",
    "operator_policy_page",
    "operator_public_notice",
    "operator_vehicle_class",
    "order_in_council",
    "procurement_award",
    "procurement_notice",
    "procurement_search",
    "public_accounts_index",
    "regulation_amendment",
    "regulation_index_entry",
    "regulation_instrument",
    "regulation_section",
    "regulation_source_law",
    "rg2_corpus_index",
    "rg2_issue_candidate",
    "toll_rule",
    "vehicle_class",
}

TEXT_KEYS = (
    "title",
    "summary",
    "description",
    "text",
    "body",
    "visible_text",
    "source_line",
    "notice_text",
    "notice_type",
    "snippet",
    "text_snippet",
    "matched_text",
    "inventory_summary",
    "request_number",
    "decision_maker",
    "filename",
    "issue_date",
    "pdf_url",
    "source_url",
    "api_path",
    "statute",
    "department_name",
    "minister",
    "oic_number",
    "oic_date",
    "makes_ns_reg",
    "regulation_number",
    "reg_first",
    "reg_last",
    "ns_reg_range_first",
    "ns_reg_range_last",
    "selection_reason",
    "reason",
)

INCREMENTAL_TARGET_TYPES = {"foipop_package", "foipop_page_text"}


COMPACT_SEGMENT_MAX_BYTES = 32 * 1024
# Bump only for semantic selection/tokenization/packing changes, not rendering.
COMPACT_SEARCH_CONTRACT = "foipop.record-search/v2;unicode61-remove_diacritics-2;utf8-pack-32768;anchors-128"


def search_content_revision(runs: list[dict], selection: dict) -> str:
    """Content/visibility/warnings/anchors only. Never accept a render version."""
    payload = {"contract": COMPACT_SEARCH_CONTRACT, "runs": runs, "selection": selection}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def record_search_segments(
    record_id: str, search_version: str, blocks: Iterable[tuple[str, str] | dict],
    *, max_bytes: int = COMPACT_SEGMENT_MAX_BYTES,
) -> Iterable[dict[str, Any]]:
    """Pack complete selected text, never source pages or snippets.

    The caller supplies metadata as a block too, so empty-artifact records remain
    searchable. Prefer block/whitespace boundaries; a single oversized token is
    split on a UTF-8 character boundary without discarding a byte of text.
    IDs are deterministic JS-safe integers, with collisions rejected by SQLite.
    """
    if not 4 <= max_bytes <= COMPACT_SEGMENT_MAX_BYTES:
        raise ValueError("segment byte limit must be between 4 and 32768")
    ordinal = 0
    body = ""
    first = last = ""
    layer = "mixed"
    anchors: list[list] = []

    def row() -> dict[str, Any]:
        identity = json.dumps([record_id, search_version, ordinal], separators=(",", ":"))
        return {
            "id": int(hashlib.sha256(identity.encode()).hexdigest()[:13], 16),
            "record_id": record_id, "search_version": search_version,
            "ordinal": ordinal, "first_block_id": first, "last_block_id": last,
            "content_layer": layer, "anchor_map_json": json.dumps(anchors, ensure_ascii=False, separators=(",", ":")),
            "body": body, "text_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        }

    for block in blocks:
        block_id, text, next_layer = (block["target_id"], block["text"], block["layer"]) if isinstance(block, dict) else (*block, "mixed")
        if next_layer not in {"metadata", "mixed", "source", "derived", "enhancement"}:
            raise ValueError("unknown search content layer")
        if not isinstance(block_id, str) or len(block_id.encode()) > 256 or not isinstance(text, str):
            raise ValueError("search blocks require string IDs and selected text")
        if not text:
            continue
        if body and layer == next_layer and len(anchors) < 128 and len((body + "\n\n" + text).encode("utf-8")) <= max_bytes:
            anchors.append([len(body) + 2, block_id])
            body += "\n\n" + text
            last = block_id
            continue
        if body:
            yield row()
            ordinal += 1
            body = ""
        layer = next_layer
        anchors = [[0, block_id]]
        remaining = text.encode("utf-8")
        while len(remaining) > max_bytes:
            piece = remaining[:max_bytes].decode("utf-8", errors="ignore")
            # Preserve whitespace rather than strip it from the selected source.
            boundary = max(piece.rfind("\n"), piece.rfind(" "))
            if boundary >= len(piece) // 2:
                piece = piece[:boundary + 1]
            body, first, last = piece, block_id, block_id
            yield row()
            ordinal += 1
            remaining = remaining[len(piece.encode("utf-8")):]
        body, first, last = remaining.decode("utf-8"), block_id, block_id
    if body:
        yield row()


def selected_text_budget(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Measure reader-text bytes and rows for the search-completeness budget.

    Read-only. This does not build an index, change the projected row set, or
    write to any database. It feeds the cost proposal recorded in
    architecture/public-export-contract.md so the owner can price full-text
    coverage before authorising it.
    """
    row_count = 0
    body_bytes = 0
    anchor_bytes = 0
    jsonl_bytes = 0
    records: set[str] = set()
    for row in rows:
        row_count += 1
        body = row.get("body") or ""
        body_bytes += len(str(body).encode("utf-8"))
        anchor_bytes += len(str(row.get("anchor_map_json") or "").encode("utf-8"))
        line = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        jsonl_bytes += len(line.encode("utf-8"))
        if row.get("record_id"):
            records.add(str(row["record_id"]))
    record_count = len(records)
    return {
        "segments": row_count,
        "records": record_count,
        "body_bytes": body_bytes,
        "anchor_map_bytes": anchor_bytes,
        "jsonl_bytes": jsonl_bytes,
        "body_bytes_per_record": round(body_bytes / record_count) if record_count else 0,
        "segments_per_record": round(row_count / record_count, 2) if record_count else 0,
        "largest_segment_bytes": COMPACT_SEGMENT_MAX_BYTES,
    }


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def stable_id(prefix: str, *parts: object) -> str:
    digest = hashlib.sha256(
        "\x1f".join("" if part is None else str(part) for part in parts).encode("utf-8")
    ).hexdigest()[:24]
    return f"{prefix}:{digest}"


def now_utc() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compact_text(parts: list[str | None]) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        text = " ".join(str(part).split())
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return "\n\n".join(out)


def collect_payload_text(payload: Any) -> list[str]:
    parts: list[str] = []
    if isinstance(payload, dict):
        for key in TEXT_KEYS:
            value = payload.get(key)
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, list):
                parts.extend(str(item) for item in value if isinstance(item, str))
        for value in payload.values():
            if isinstance(value, dict):
                parts.extend(collect_payload_text(value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, (dict, list)):
                        parts.extend(collect_payload_text(item))
                    elif isinstance(item, str) and len(item) > 20:
                        parts.append(item)
    elif isinstance(payload, list):
        for item in payload:
            parts.extend(collect_payload_text(item))
    return parts


def upsert_search(
    connection: sqlite3.Connection,
    *,
    target_type: str,
    target_id: str,
    title: str,
    body: str,
    metadata: dict[str, Any],
    updated_at: str,
    sync_fts: bool = False,
) -> int:
    if not body.strip() and not title.strip():
        return 0
    connection.execute(
        """
        INSERT INTO search_documents (
            search_id, target_type, target_id, title, body, metadata_json, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(target_type, target_id) DO UPDATE SET
            title = excluded.title,
            body = excluded.body,
            metadata_json = excluded.metadata_json,
            updated_at = excluded.updated_at
        """,
        (
            stable_id("search", target_type, target_id),
            target_type,
            target_id,
            title or target_id,
            body,
            json_text(metadata),
            updated_at,
        ),
    )
    if sync_fts:
        row = connection.execute(
            """
            SELECT rowid, title, body, metadata_json
            FROM search_documents
            WHERE target_type = ? AND target_id = ?
            """,
            (target_type, target_id),
        ).fetchone()
        connection.execute(
            """
            INSERT INTO search_documents_fts(rowid, title, body, metadata_json)
            VALUES (?, ?, ?, ?)
            """,
            (row["rowid"], row["title"], row["body"], row["metadata_json"]),
        )
    return 1


def sql_in(values: Iterable[str]) -> tuple[str, tuple[str, ...]]:
    """Return a non-empty SQL IN clause and deterministic parameter tuple."""
    unique_values = tuple(sorted(set(values)))
    if not unique_values:
        raise ValueError("SQL IN clause requires at least one value")
    return ",".join("?" for _ in unique_values), unique_values


def project_scraper_records(connection: sqlite3.Connection, updated_at: str) -> int:
    count = 0
    placeholders = ",".join("?" for _ in SEARCHABLE_SCRAPER_RECORD_TYPES)
    rows = connection.execute(
        f"""
        SELECT scraper_record_id, record_id, endpoint_id, authority_id, record_type,
               source_family, source_key, source_url, canonical_url, observed_at,
               quality_flags_json, payload_json
        FROM scraper_records
        WHERE record_type IN ({placeholders})
        """,
        sorted(SEARCHABLE_SCRAPER_RECORD_TYPES),
    )
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        quality_flags = json.loads(row["quality_flags_json"] or "[]")
        text_parts = collect_payload_text(payload)
        title = (
            payload.get("title")
            or payload.get("request_number")
            or payload.get("source_key")
            or row["source_key"]
            or row["record_id"]
        )
        body = compact_text([str(title), *text_parts])
        metadata = {
            "projection_source": "scraper_records",
            "record_id": row["record_id"],
            "endpoint_id": row["endpoint_id"],
            "authority_id": row["authority_id"],
            "record_type": row["record_type"],
            "source_family": row["source_family"],
            "source_key": row["source_key"],
            "source_url": row["source_url"],
            "canonical_url": row["canonical_url"],
            "observed_at": row["observed_at"],
            "quality_flags": quality_flags,
        }
        count += upsert_search(
            connection,
            target_type="scraper_record",
            target_id=row["scraper_record_id"],
            title=str(title or row["record_type"]),
            body=body,
            metadata=metadata,
            updated_at=updated_at,
        )
    return count


def project_operator_domain_tables(connection: sqlite3.Connection, updated_at: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    if table_exists(connection, "operator_fare_rules"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_fare_rule_id, scraper_record_id, source_url, observed_at,
                   page_path, api_path, vehicle_label, vehicle_class, axle_count,
                   primary_amount, primary_amount_cents, amounts_json, source_line,
                   public_ready, review_status
            FROM operator_fare_rules
            """
        ):
            title = compact_text([
                "Cobequid Pass fare",
                row["vehicle_label"],
                row["primary_amount"],
            ]).replace("\n\n", " - ")
            metadata = dict(row)
            metadata["projection_source"] = "operator_fare_rules"
            count += upsert_search(
                connection,
                target_type="operator_fare_rule",
                target_id=row["operator_fare_rule_id"],
                title=title,
                body=compact_text([title, row["source_line"], row["source_url"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_fare_rules"] = count

    if table_exists(connection, "operator_policy_pages"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_policy_page_id, scraper_record_id, page_path, title,
                   source_url, observed_at, is_app_shell, visible_text,
                   fare_rule_count, public_notice_count, review_status
            FROM operator_policy_pages
            """
        ):
            title = row["title"] or f"Cobequid Pass page {row['page_path']}"
            metadata = dict(row)
            metadata.pop("visible_text", None)
            metadata["projection_source"] = "operator_policy_pages"
            count += upsert_search(
                connection,
                target_type="operator_policy_page",
                target_id=row["operator_policy_page_id"],
                title=title,
                body=compact_text([title, row["page_path"], row["visible_text"], row["source_url"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_policy_pages"] = count

    if table_exists(connection, "operator_public_notices"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_public_notice_id, scraper_record_id, source_url,
                   observed_at, page_path, api_path, notice_type, notice_text,
                   review_status
            FROM operator_public_notices
            """
        ):
            title = row["notice_type"] or "Cobequid Pass public notice"
            metadata = dict(row)
            metadata["projection_source"] = "operator_public_notices"
            count += upsert_search(
                connection,
                target_type="operator_public_notice",
                target_id=row["operator_public_notice_id"],
                title=title,
                body=compact_text([title, row["notice_text"], row["source_url"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_public_notices"] = count

    if table_exists(connection, "operator_vehicle_classes"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_vehicle_class_id, scraper_record_id, source_url,
                   observed_at, api_path, toll_category_id, category_code,
                   category_description, fare_group, fields_json, review_status
            FROM operator_vehicle_classes
            """
        ):
            title = row["category_description"] or row["category_code"] or "Cobequid Pass vehicle class"
            metadata = dict(row)
            metadata["projection_source"] = "operator_vehicle_classes"
            count += upsert_search(
                connection,
                target_type="operator_vehicle_class",
                target_id=row["operator_vehicle_class_id"],
                title=title,
                body=compact_text([title, row["category_code"], row["fare_group"], row["fields_json"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_vehicle_classes"] = count

    if table_exists(connection, "operator_account_profiles"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_account_profile_id, scraper_record_id, source_url,
                   observed_at, api_path, account_profile_id, profile_name,
                   profile_text, account_type, account_subtype, fields_json,
                   review_status
            FROM operator_account_profiles
            """
        ):
            title = row["profile_name"] or "Cobequid Pass account profile"
            metadata = dict(row)
            metadata["projection_source"] = "operator_account_profiles"
            count += upsert_search(
                connection,
                target_type="operator_account_profile",
                target_id=row["operator_account_profile_id"],
                title=title,
                body=compact_text([title, row["profile_text"], row["account_type"], row["fields_json"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_account_profiles"] = count

    if table_exists(connection, "operator_api_captures"):
        count = 0
        for row in connection.execute(
            """
            SELECT operator_api_capture_id, scraper_record_id, source_url,
                   observed_at, api_path, is_json, top_level_type,
                   top_level_keys_json, byte_size, note, review_status
            FROM operator_api_captures
            """
        ):
            title = f"Cobequid Pass API capture {row['api_path'] or row['source_url']}"
            metadata = dict(row)
            metadata["projection_source"] = "operator_api_captures"
            count += upsert_search(
                connection,
                target_type="operator_api_capture",
                target_id=row["operator_api_capture_id"],
                title=title,
                body=compact_text([title, row["top_level_keys_json"], row["note"], row["source_url"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["operator_api_captures"] = count
    return counts


def project_procurement_domain_tables(connection: sqlite3.Connection, updated_at: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    if table_exists(connection, "procurement_search_runs"):
        count = 0
        for row in connection.execute(
            """
            SELECT procurement_search_run_id, scraper_record_id, source_url,
                   observed_at, query, source_surface, match_count, total_records,
                   blocked, pagination_json, review_status
            FROM procurement_search_runs
            """
        ):
            title = f"Procurement search {row['query'] or ''} {row['source_surface'] or ''}".strip()
            metadata = dict(row)
            metadata["projection_source"] = "procurement_search_runs"
            count += upsert_search(
                connection,
                target_type="procurement_search_run",
                target_id=row["procurement_search_run_id"],
                title=title,
                body=compact_text([title, row["source_url"], row["pagination_json"]]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["procurement_search_runs"] = count

    if table_exists(connection, "procurement_notices"):
        count = 0
        for row in connection.execute(
            """
            SELECT procurement_notice_id, scraper_record_id, source_url, observed_at,
                   solicitation_number, tender_id, title, description, status,
                   solicitation_type, posted_at, closing_at, procurement_entity,
                   end_user_entity, source_surface, record_scope, detail_url,
                   api_detail_url, attachment_count, matched_terms_json,
                   relevance_score, relevance_category, review_status
            FROM procurement_notices
            """
        ):
            title = row["title"] or row["solicitation_number"] or "Procurement notice"
            metadata = dict(row)
            metadata["projection_source"] = "procurement_notices"
            count += upsert_search(
                connection,
                target_type="procurement_notice",
                target_id=row["procurement_notice_id"],
                title=title,
                body=compact_text([
                    title,
                    row["solicitation_number"],
                    row["description"],
                    row["status"],
                    row["procurement_entity"],
                    row["end_user_entity"],
                    row["detail_url"],
                    row["matched_terms_json"],
                    row["relevance_category"],
                ]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["procurement_notices"] = count

    if table_exists(connection, "procurement_awards"):
        count = 0
        for row in connection.execute(
            """
            SELECT procurement_award_id, scraper_record_id, source_url, observed_at,
                   solicitation_number, tender_id, altp_id, title, vendor,
                   award_value, award_amount, currency, award_date, status,
                   source_surface, record_scope, detail_url, matched_terms_json,
                   bid_records_json, award_records_json, relevance_score,
                   relevance_category, review_status
            FROM procurement_awards
            """
        ):
            title = row["title"] or row["solicitation_number"] or row["altp_id"] or "Procurement award"
            metadata = dict(row)
            metadata["projection_source"] = "procurement_awards"
            count += upsert_search(
                connection,
                target_type="procurement_award",
                target_id=row["procurement_award_id"],
                title=title,
                body=compact_text([
                    title,
                    row["solicitation_number"],
                    row["altp_id"],
                    row["vendor"],
                    row["award_value"],
                    row["status"],
                    row["detail_url"],
                    row["matched_terms_json"],
                    row["relevance_category"],
                ]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["procurement_awards"] = count

    if table_exists(connection, "contract_followup_candidates"):
        count = 0
        for row in connection.execute(
            """
            SELECT contract_followup_candidate_id, scraper_record_id, source_url,
                   observed_at, solicitation_number, title, detail_url, reason,
                   relevance_score, relevance_category, review_status
            FROM contract_followup_candidates
            """
        ):
            title = row["title"] or row["solicitation_number"] or "Contract follow-up candidate"
            metadata = dict(row)
            metadata["projection_source"] = "contract_followup_candidates"
            count += upsert_search(
                connection,
                target_type="contract_followup_candidate",
                target_id=row["contract_followup_candidate_id"],
                title=title,
                body=compact_text([
                    title,
                    row["solicitation_number"],
                    row["reason"],
                    row["detail_url"],
                    row["relevance_category"],
                ]),
                metadata=metadata,
                updated_at=updated_at,
            )
        counts["contract_followup_candidates"] = count
    return counts


def project_foipop_packages(
    connection: sqlite3.Connection,
    updated_at: str,
    *,
    asset_ids: set[str] | None = None,
    sync_fts: bool = False,
) -> int:
    count = 0
    if not table_exists(connection, "foipop_packages"):
        return 0
    where = ""
    parameters: tuple[str, ...] = ()
    if asset_ids is not None:
        if not asset_ids:
            return 0
        placeholders, parameters = sql_in(asset_ids)
        where = f" WHERE asset_id IN ({placeholders})"
    rows = connection.execute(
        """
        SELECT asset_id, request_number, decision_maker, source_type, domain_category,
               title, description, inventory_summary, date_complete_received,
               date_closed, publication_date, catalog_permalink, source_url,
               download_url, local_pdf_uri, pdf_sha256, pdf_byte_size,
               ocr_status, page_count, mean_ocr_confidence, has_figures, needs_vision_pass,
               pages_needing_vision
        FROM foipop_packages
        """ + where,
        parameters,
    )
    for row in rows:
        title = row["title"] or row["request_number"] or row["asset_id"]
        body = compact_text([
            title,
            row["request_number"],
            row["decision_maker"],
            row["source_type"],
            row["description"],
            row["inventory_summary"],
        ])
        metadata = dict(row)
        metadata["projection_source"] = "foipop_packages"
        count += upsert_search(
            connection,
            target_type="foipop_package",
            target_id=row["asset_id"],
            title=title,
            body=body,
            metadata=metadata,
            updated_at=updated_at,
            sync_fts=sync_fts,
        )
    return count


def project_foipop_pages(
    connection: sqlite3.Connection,
    updated_at: str,
    *,
    asset_ids: set[str] | None = None,
    target_ids: set[str] | None = None,
    sync_fts: bool = False,
) -> int:
    count = 0
    if not table_exists(connection, "foipop_page_texts"):
        return 0
    clauses: list[str] = []
    parameters: tuple[str, ...] = ()
    if asset_ids:
        placeholders, values = sql_in(asset_ids)
        clauses.append(f"t.asset_id IN ({placeholders})")
        parameters += values
    if target_ids:
        placeholders, values = sql_in(target_ids)
        clauses.append(f"t.page_text_id IN ({placeholders})")
        parameters += values
    if asset_ids is not None and target_ids is not None and not clauses:
        return 0
    where = f" WHERE {' OR '.join(clauses)}" if clauses else ""
    rows = connection.execute(
        """
        SELECT t.page_text_id, t.page_id, t.asset_id, t.page_number, t.text_source,
               t.text, t.engine, t.model, t.confidence, t.review_status,
               p.request_number, p.decision_maker, p.source_type, p.date_closed,
               p.publication_date, p.title AS package_title, p.description,
               pg.needs_vision_pass, pg.has_figure, pg.page_image_uri,
               pg.low_conf_fraction
        FROM foipop_page_texts t
        JOIN foipop_packages p ON p.asset_id = t.asset_id
        JOIN foipop_pages pg ON pg.page_id = t.page_id
        """ + where,
        parameters,
    )
    for row in rows:
        title = f"{row['request_number'] or row['asset_id']} p. {row['page_number']} ({row['text_source']})"
        metadata = dict(row)
        metadata.pop("text", None)
        metadata["projection_source"] = "foipop_page_texts"
        count += upsert_search(
            connection,
            target_type="foipop_page_text",
            target_id=row["page_text_id"],
            title=title,
            body=row["text"],
            metadata=metadata,
            updated_at=updated_at,
            sync_fts=sync_fts,
        )
    return count


def table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def parse_changed_target(value: str) -> tuple[str, str]:
    target_type, separator, target_id = value.partition(":")
    if not separator or not target_type or not target_id:
        raise ValueError(
            f"invalid changed target {value!r}; use TARGET_TYPE:TARGET_ID"
        )
    return target_type, target_id


def delete_search_targets(
    connection: sqlite3.Connection,
    targets: Iterable[tuple[str, str]],
) -> int:
    """Remove projection rows and their FTS entries for an exact target set."""
    unique_targets = sorted(set(targets))
    if not unique_targets:
        return 0
    connection.execute(
        "CREATE TEMP TABLE changed_search_targets (target_type TEXT, target_id TEXT, "
        "PRIMARY KEY (target_type, target_id))"
    )
    try:
        connection.executemany(
            "INSERT INTO changed_search_targets(target_type, target_id) VALUES (?, ?)",
            unique_targets,
        )
        rows = connection.execute(
            """
            SELECT d.rowid, d.title, d.body, d.metadata_json
            FROM search_documents AS d
            JOIN changed_search_targets AS changed
              ON changed.target_type = d.target_type
             AND changed.target_id = d.target_id
            """
        ).fetchall()
        for row in rows:
            connection.execute(
                """
                INSERT INTO search_documents_fts(
                    search_documents_fts, rowid, title, body, metadata_json
                ) VALUES ('delete', ?, ?, ?, ?)
                """,
                (row["rowid"], row["title"], row["body"], row["metadata_json"]),
            )
        connection.execute(
            """
            DELETE FROM search_documents
            WHERE rowid IN (
                SELECT d.rowid
                FROM search_documents AS d
                JOIN changed_search_targets AS changed
                  ON changed.target_type = d.target_type
                 AND changed.target_id = d.target_id
            )
            """
        )
        return len(rows)
    finally:
        connection.execute("DROP TABLE changed_search_targets")


def refresh(
    database: Path,
    *,
    changed_targets: Iterable[str | tuple[str, str]] = (),
    changed_assets: Iterable[str] = (),
) -> dict[str, int]:
    """Refresh only specified search targets and/or all searchable rows for assets.

    A changed target is ``TARGET_TYPE:TARGET_ID`` (or an equivalent tuple).
    A changed asset refreshes its package row and every page-text row, including
    stale page-text projection rows whose canonical source was removed.
    """
    targets_by_type: dict[str, set[str]] = {}
    for value in changed_targets:
        target_type, target_id = (
            parse_changed_target(value) if isinstance(value, str) else value
        )
        if not target_type or not target_id:
            raise ValueError("changed targets require non-empty type and id")
        if target_type not in INCREMENTAL_TARGET_TYPES:
            supported = ", ".join(sorted(INCREMENTAL_TARGET_TYPES))
            raise ValueError(
                f"unsupported incremental target type {target_type!r}; supported types: {supported}"
            )
        targets_by_type.setdefault(target_type, set()).add(target_id)
    asset_ids = {asset_id for asset_id in changed_assets if asset_id}

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        if not targets_by_type and not asset_ids:
            return {
                "deleted": 0,
                "projected": 0,
                "search_documents": int(connection.execute("SELECT COUNT(*) FROM search_documents").fetchone()[0]),
                "search_documents_fts": int(connection.execute("SELECT COUNT(*) FROM search_documents_fts").fetchone()[0]),
            }

        affected_targets = {
            (target_type, target_id)
            for target_type, target_ids in targets_by_type.items()
            for target_id in target_ids
        }
        affected_targets.update(("foipop_package", asset_id) for asset_id in asset_ids)
        if asset_ids:
            placeholders, parameters = sql_in(asset_ids)
            affected_targets.update(
                (row["target_type"], row["target_id"])
                for row in connection.execute(
                    f"""
                    SELECT target_type, target_id
                    FROM search_documents
                    WHERE target_type = 'foipop_page_text'
                      AND json_extract(metadata_json, '$.asset_id') IN ({placeholders})
                    """,
                    parameters,
                )
            )

        updated_at = now_utc()
        with connection:
            deleted = delete_search_targets(connection, affected_targets)
            counts = {
                "foipop_packages": project_foipop_packages(
                    connection,
                    updated_at,
                    asset_ids=asset_ids | targets_by_type.get("foipop_package", set()),
                    sync_fts=True,
                ),
                "foipop_page_texts": project_foipop_pages(
                    connection,
                    updated_at,
                    asset_ids=asset_ids,
                    target_ids=targets_by_type.get("foipop_page_text", set()),
                    sync_fts=True,
                ),
            }
            counts["deleted"] = deleted
            counts["projected"] = sum(
                value for key, value in counts.items() if key not in {"deleted", "projected"}
            )
            counts["search_documents"] = int(
                connection.execute("SELECT COUNT(*) FROM search_documents").fetchone()[0]
            )
            counts["search_documents_fts"] = int(
                connection.execute("SELECT COUNT(*) FROM search_documents_fts").fetchone()[0]
            )
        return counts


def rebuild(
    database: Path,
    *,
    acknowledge_full_rebuild: bool = False,
) -> dict[str, int]:
    if not acknowledge_full_rebuild:
        raise ValueError(
            "full search projection rebuild refused; pass "
            "--acknowledge-full-rebuild after confirming a corpus-wide rebuild is intended"
        )
    updated_at = now_utc()
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute("DELETE FROM search_documents_fts")
            connection.execute("DELETE FROM search_documents")
            counts = {
                "scraper_records": project_scraper_records(connection, updated_at),
                "foipop_packages": project_foipop_packages(connection, updated_at),
                "foipop_page_texts": project_foipop_pages(connection, updated_at),
            }
            counts.update(project_operator_domain_tables(connection, updated_at))
            counts.update(project_procurement_domain_tables(connection, updated_at))
            connection.execute("INSERT INTO search_documents_fts(search_documents_fts) VALUES('rebuild')")
            counts["search_documents"] = int(
                connection.execute("SELECT COUNT(*) FROM search_documents").fetchone()[0]
            )
            counts["search_documents_fts"] = int(
                connection.execute("SELECT COUNT(*) FROM search_documents_fts").fetchone()[0]
            )
        return counts


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument(
        "--acknowledge-full-rebuild",
        action="store_true",
        help="Acknowledge that this command deletes and rebuilds the entire search projection.",
    )
    parser.add_argument(
        "--changed-target",
        action="append",
        default=[],
        metavar="TARGET_TYPE:TARGET_ID",
        help="Refresh exactly one changed projection target; may be repeated.",
    )
    parser.add_argument(
        "--changed-asset",
        action="append",
        default=[],
        metavar="ASSET_ID",
        help="Refresh a FOIPOP package and all of its page-text targets; may be repeated.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.database = args.database or runtime_paths.canonical_database()
    try:
        if args.acknowledge_full_rebuild:
            if args.changed_target or args.changed_asset:
                raise ValueError(
                    "--acknowledge-full-rebuild cannot be combined with incremental selectors"
                )
            counts = rebuild(Path(args.database), acknowledge_full_rebuild=True)
        elif args.changed_target or args.changed_asset:
            counts = refresh(
                Path(args.database),
                changed_targets=args.changed_target,
                changed_assets=args.changed_asset,
            )
        else:
            raise ValueError(
                "select --changed-target/--changed-asset for an incremental refresh, or "
                "pass --acknowledge-full-rebuild for a corpus-wide rebuild"
            )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for key, value in counts.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
