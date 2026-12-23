"""Bounded compact-v2 import primitives. No network without the publish CLI's --execute.

One row per statement/request limits an FTS surprise to one insert. The stop
budget uses D1 meta.rows_written, NOT SQLite changes or an estimated FTS factor.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

ORDER = ("public_releases", "record_search_sets", "records", "record_search_segments", "record_facets", "release_records")
# foipop.compact-layout/v1: membership deltas, then the layout row LAST, so a partial import
# never leaves a layout row whose lineage names missing membership.
LAYOUT_ORDER = ("public_releases", "record_search_sets", "records", "record_search_segments", "record_facets",
                "release_membership", "release_layouts")
CONTENT_TABLES = ("record_search_sets", "records", "record_search_segments", "record_facets")
KEYS = {
    "public_releases": ("release_id",), "record_search_sets": ("record_id", "search_version"),
    "records": ("record_id", "artifact_version"), "record_search_segments": ("id",),
    "record_facets": ("record_id", "artifact_version", "facet", "value"),
    "release_records": ("release_id", "record_id"), "release_membership": ("release_id", "record_id"),
    "release_layouts": ("release_id",),
}
# Mirrors compact-search.ts membershipSource(): a record's row from the last lineage level.
# A record resolves to its row from the newest lineage level: the level of a release is the
# position of its quoted id in the canonical lineage JSON. Bind the lineage JSON twice.
LAYOUT_MEMBERSHIP_SQL = ("SELECT record_id, artifact_version, max(instr(?, '\"' || release_id || '\"')) AS level "
                         "FROM release_membership WHERE instr(?, '\"' || release_id || '\"') > 0 GROUP BY record_id")
MEMBERSHIP_PAGE = 1000
MAX_SQL_BYTES = 100_000
MAX_ROW_BYTES = 90 * 1024
MAX_PARAMS = 100
DEFAULT_BUDGET = 12_000  # ~5x the 2,347 a real 25-record batch wrote (2026-10-10)
MAX_PLAN_BYTES = 64 * 1024 * 1024
MAX_PLAN_ROWS = 20_000


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: bytes):
    return hashlib.sha256(value).hexdigest()


def durable_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    with tmp.open("w", encoding="utf-8") as handle:
        os.chmod(tmp, 0o600)
        handle.write(canonical(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def identifier(value):
    if not value or not all(c.isascii() and (c.isalnum() or c == "_") for c in value) or value[0].isdigit():
        raise ValueError("unsafe SQL identifier")
    return '"' + value + '"'


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int) and abs(value) <= 2**53 - 1:
        return str(value)
    if isinstance(value, str) and "\0" not in value:
        return "'" + value.replace("'", "''") + "'"
    raise ValueError("unsupported or unsafe compact scalar")


def insert_sql(table, row):
    columns = sorted(row)
    if not columns or len(columns) > MAX_PARAMS or len(canonical(row).encode()) > MAX_ROW_BYTES:
        raise ValueError("compact row/parameter bound exceeded")
    sql = f"INSERT INTO {identifier(table)} ({','.join(map(identifier, columns))}) VALUES ({','.join(literal(row[c]) for c in columns)});"
    if len((sql + "\n").encode()) > MAX_SQL_BYTES:
        raise ValueError("serialized SQL exceeds D1 100000-byte statement bound; adapt the producer, never truncate")
    return sql


def load_rows(directory: Path):
    names = {p.stem for p in directory.glob("*.jsonl")}
    if names != set(ORDER):
        raise ValueError("expected exactly six compact v2 JSONL tables")
    return load_plan([(table, directory / f"{table}.jsonl") for table in ORDER])


def load_layout_plan(projection: Path, *, delta: bool):
    """Rows a layout release writes: its release row, content rows (only the delta against
    the prior projection for a successor; all of them for a first candidate), its membership
    delta and its layout row. Inherited members cost nothing here."""
    d1, content = projection / "d1_jsonl", projection / ("delta" if delta else "d1_jsonl")
    names = {p.stem for p in d1.glob("*.jsonl")}
    if names != {*CONTENT_TABLES, "public_releases", "release_membership", "release_layouts"}:
        raise ValueError("expected the seven compact layout JSONL tables")
    return load_plan([(table, (content if table in CONTENT_TABLES else d1) / f"{table}.jsonl") for table in LAYOUT_ORDER])


def load_plan(sources):
    # Validate ALL bounds before the first remote write. A small candidate only.
    batches = []
    plan_bytes = 0
    for table, path in sources:
        with path.open(encoding="utf-8") as handle:
            while line := handle.readline(MAX_ROW_BYTES + 2):
                if len(line.encode()) > MAX_ROW_BYTES + 1:
                    raise ValueError("input JSONL row exceeds compact row bound")
                row = json.loads(line)
                sql = insert_sql(table, row)
                plan_bytes += len(sql.encode()) + len(line.encode())
                if plan_bytes > MAX_PLAN_BYTES or len(batches) >= MAX_PLAN_ROWS:
                    raise ValueError("small-batch plan bound exceeded; use a smaller sealed population")
                batches.append({"table": table, "row": row, "sql": sql, "sha256": digest(sql.encode())})
    return batches


def results(response):
    if not isinstance(response, dict) or response.get("success") is not True or not isinstance(response.get("result"), list):
        raise ValueError("D1 response not successful; write outcome may be unknown")
    if not response["result"] or any(item.get("success") is not True for item in response["result"]):
        raise ValueError("D1 statement failed; write outcome may be unknown")
    return response["result"]


def rows_written(response):
    total = 0
    for item in results(response):
        value = item.get("meta", {}).get("rows_written")
        if type(value) is not int or value < 0:
            raise ValueError("D1 did not return actual meta.rows_written; stop, do not infer zero")
        total += value
    return total


class Journal:
    """Caller holds an exclusive flock for this target for the entire command."""
    def __init__(self, directory: Path, identity: dict, budget=DEFAULT_BUDGET):
        self.directory = directory
        self.path = directory / "progress.json"
        if type(budget) is not int or budget <= 0:
            raise ValueError("budget must be positive")
        self.budget = budget
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {
            "identity": identity, "rows_written": 0, "batches": [], "pending": None,
        }
        if self.state["identity"] != identity:
            raise ValueError("journal target/input identity mismatch")
        self.save()

    def save(self):
        durable_json(self.path, self.state)

    def recover(self):
        pending = self.state["pending"]
        if not pending:
            return
        receipt = self.directory / pending["response_file"]
        if not receipt.exists():
            raise RuntimeError("ambiguous D1 outcome: reconcile exact rows AND recover actual API write receipt before continuing; no automatic resend")
        self.finish(json.loads(receipt.read_text()))

    def finish(self, response):
        count = rows_written(response)
        pending = self.state["pending"]
        self.state["rows_written"] += count
        self.state["batches"].append({**pending, "rows_written": count,
                                      "cumulative_rows_written": self.state["rows_written"]})
        self.state["pending"] = None
        self.save()

    def write(self, transport, sql, *, label):
        self.recover()
        if self.state["rows_written"] >= self.budget:
            raise RuntimeError("cumulative D1 rows_written stop budget reached")
        index = len(self.state["batches"])
        pending = {"index": index, "label": label, "request_sha256": digest(sql.encode()),
                   "response_file": f"batch-{index:06d}.response.json"}
        durable_json(self.directory / f"batch-{index:06d}.request.json", {"sql": sql})
        self.state["pending"] = pending
        self.save()  # Intent is durable BEFORE sending. No blind retry on failure.
        response = transport.query(sql)
        durable_json(self.directory / pending["response_file"], response)
        self.finish(response)
        return response


def query_rows(transport, sql, params=()):
    return results(transport.query(sql, params))[0]["results"]


def compare_row(transport, batch):
    table, row = batch["table"], batch["row"]
    keys = KEYS[table]
    where = " AND ".join(f"{identifier(k)} IS ?" for k in keys)
    found = query_rows(transport, f"SELECT * FROM {identifier(table)} WHERE {where}", [row[k] for k in keys])
    if not found:
        return False
    # The one mutable control field is changed by activation, never by import.
    expected, actual = dict(row), dict(found[0])
    if table == "public_releases":
        expected.pop("status"); actual.pop("status")
    if len(found) != 1 or actual != expected:
        raise ValueError(f"immutable {table} identity collision; no REPLACE/IGNORE")
    return True


def import_rows(transport, batches, journal):
    journal.recover()
    marker = query_rows(transport, "SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'")
    if marker != [{"schema_value": "foipop.compact-store/v2"}]:
        raise ValueError("refusing non-v2 target")
    inserted = skipped = 0
    for batch in batches:
        if compare_row(transport, batch):
            skipped += 1
            continue
        journal.write(transport, batch["sql"], label=batch["table"])
        if not compare_row(transport, batch):
            raise ValueError("insert not present on exact readback")
        inserted += 1
    return {"inserted": inserted, "exact_existing": skipped, "rows_written": journal.state["rows_written"]}


def effective_members(transport, release_id):
    """(layout row or None, sorted [{record_id, artifact_version}]) as the Worker resolves them."""
    layouts = query_rows(transport, "SELECT * FROM release_layouts WHERE release_id=?", [release_id])
    if not layouts:
        return None, query_rows(transport, "SELECT record_id,artifact_version FROM release_records WHERE release_id=? ORDER BY record_id", [release_id])
    lineage = layouts[0]["membership_lineage_json"]
    members, after = [], ""
    while True:
        # Keyset page inside the scan: the (record_id, release_id) key makes each page a seek.
        page = query_rows(transport, "SELECT record_id, artifact_version, max(instr(?, '\"' || release_id || '\"')) AS level "
                                     "FROM release_membership WHERE record_id > ? AND instr(?, '\"' || release_id || '\"') > 0 "
                                     "GROUP BY record_id ORDER BY record_id LIMIT ?", [lineage, after, lineage, MEMBERSHIP_PAGE])
        page = [{"record_id": r["record_id"], "artifact_version": r["artifact_version"]} for r in page]
        members += page
        if len(page) < MEMBERSHIP_PAGE:
            return layouts[0], members
        after = page[-1]["record_id"]


def verify_layout_rows(transport, batches, release_id, journal, *, members, counts):
    """A layout release is verified by its own sealed rows plus what it inherits: the lineage
    must extend its base's lineage, the resolved membership must equal the sealed members,
    and the inherited content must be present for every member (counts and foreign keys)."""
    for batch in batches:
        if not compare_row(transport, batch):
            raise ValueError("candidate missing sealed row")
    layout, resolved = effective_members(transport, release_id)
    if layout is None:
        raise ValueError("candidate layout row missing")
    lineage = json.loads(layout["membership_lineage_json"])
    own = [lineage[-1]] if lineage and lineage[-1] == release_id else []
    ancestors = lineage[:len(lineage) - len(own)]
    if ancestors:
        base = query_rows(transport, "SELECT membership_lineage_json FROM release_layouts WHERE release_id=?", [layout["membership_base_release_id"]])
        if len(base) != 1 or json.loads(base[0]["membership_lineage_json"]) != ancestors:
            raise ValueError("candidate lineage does not extend its base release")
    elif not own:
        raise ValueError("candidate layout has no membership level")
    if resolved != sorted(members, key=lambda item: item["record_id"]):
        raise ValueError("candidate membership differs from sealed population")
    if len(resolved) != layout["member_count"]:
        raise ValueError("candidate member count differs from its layout row")
    selected = ("WITH e AS (SELECT record_id, artifact_version FROM (" + LAYOUT_MEMBERSHIP_SQL + ")) ")
    for table in ("records", "record_facets", "record_search_sets", "record_search_segments"):
        join = ("JOIN records v USING(record_id,search_version) JOIN e ON e.record_id=v.record_id "
                "AND e.artifact_version=v.artifact_version") if table in ("record_search_sets", "record_search_segments") else "JOIN e USING(record_id,artifact_version)"
        count = query_rows(transport, f"{selected}SELECT count(*) AS n FROM {table} r {join}", [layout["membership_lineage_json"]] * 2)[0]["n"]
        if count != counts[table]:
            raise ValueError(f"unexpected selected {table} rows")
    return finish_verification(transport, journal, len(resolved))


def finish_verification(transport, journal, membership_count):
    if query_rows(transport, "PRAGMA foreign_key_check"):
        raise ValueError("candidate foreign keys failed")
    if query_rows(transport, "SELECT 1 FROM record_search_sets t WHERE segment_count != (SELECT count(*) FROM record_search_segments s WHERE s.record_id=t.record_id AND s.search_version=t.search_version) LIMIT 1"):
        raise ValueError("candidate search-set counts differ")
    # rank=1 checks the external-content FTS postings too. Never rebuild FTS.
    # D1 may charge this command; always retain its actual write metadata.
    journal.write(transport, "INSERT INTO record_search_fts(record_search_fts,rank) VALUES ('integrity-check',1);", label="verify-fts")
    return {"membership_count": membership_count, "verified": True, "rows_written": journal.state["rows_written"]}


def verify_rows(transport, batches, release_id, journal):
    for batch in batches:
        if not compare_row(transport, batch):
            raise ValueError("candidate missing sealed row")
    members = query_rows(transport, "SELECT record_id,artifact_version FROM release_records WHERE release_id=? ORDER BY record_id", [release_id])
    expected = sorted(({k: b["row"][k] for k in ("record_id", "artifact_version")} for b in batches if b["table"] == "release_records"), key=lambda x: x["record_id"])
    if members != expected:
        raise ValueError("candidate membership differs from sealed population")
    # Exact per-row comparisons above plus set counts reject unexpected selected
    # rows, including an extra facet that would not violate any foreign key.
    for table in ("records", "record_facets", "record_search_sets", "record_search_segments"):
        join = ("JOIN records v USING(record_id,search_version) JOIN release_records m "
                "ON m.record_id=v.record_id AND m.artifact_version=v.artifact_version") if table in ("record_search_sets", "record_search_segments") else "JOIN release_records m USING(record_id,artifact_version)"
        count = query_rows(transport, f"SELECT count(*) AS n FROM {table} r {join} WHERE m.release_id=?", [release_id])[0]["n"]
        if count != sum(b["table"] == table for b in batches):
            raise ValueError(f"unexpected selected {table} rows")
    return finish_verification(transport, journal, len(members))
