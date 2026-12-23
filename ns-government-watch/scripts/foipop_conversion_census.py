"""Private frozen-input census reader. This is not a publication/acceptance schema."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path
from typing import Iterator

SCHEMA = "foipop.conversion-census/v1"


class SourceDrift(RuntimeError):
    """A pinned source changed; do not combine input generations."""


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stat_identity(path: Path) -> dict:
    s = path.stat()
    return {k: getattr(s, "st_" + k) for k in ("dev", "ino", "size", "mtime_ns", "ctime_ns")}


def file_digest(path: Path) -> str:
    before = stat_identity(path)
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    if stat_identity(path) != before:
        raise SourceDrift(f"file changed while hashing: {path}")
    return h.hexdigest()


def readonly(path: Path) -> sqlite3.Connection:
    if not path.is_absolute():
        raise ValueError("database path must be absolute")
    c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def database_identity(path: Path) -> dict:
    before = stat_identity(path)
    # A writer/maintenance journal is a stop, not permission to recover it.
    check_database(path, before)
    with closing(readonly(path)) as c:
        schema = [tuple(r) for r in c.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name")]
        info = dict(c.execute("SELECT key,value FROM schema_info")) if any(
            r[1] == "schema_info" for r in schema) else {}
    check_database(path, before)
    return {"path": str(path), "stat": before, "schema_sha256": digest(encoded(schema)), "schema_info": info}


def check_database(path: Path, expected: dict) -> None:
    if stat_identity(path) != expected:
        raise SourceDrift(f"database generation changed: {path}")
    for suffix in ("-journal", "-wal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise SourceDrift(f"database maintenance/sidecar present: {sidecar}")


def scan_rows(path: Path, identity: dict, table: str, batch_size: int = 256) -> Iterator[dict]:
    """Indexed rowid batches; fully fetch/close before any processing or yielding."""
    if not table.replace("_", "").isalnum():
        raise ValueError("invalid table identifier")
    last = -1
    while True:
        check_database(path, identity["stat"])
        with closing(readonly(path)) as c:
            rows = c.execute(f'SELECT rowid AS __cursor__, * FROM "{table}" '
                             'WHERE rowid>? ORDER BY rowid LIMIT ?', (last, batch_size)).fetchall()
        check_database(path, identity["stat"])
        if not rows:
            break
        for row in rows:
            result = dict(row)
            last = result.pop("__cursor__")
            yield result


class Census:
    """Read a sealed census without a canonical connection for frozen payloads.

    Use as a context manager. Sources are internal citations, never public routes.
    Alternatives not frozen are strict hash-bound references, not silently refreshed.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()
        if self.path.is_dir():
            self.path /= "census.sqlite"
        self.manifest = json.loads((self.path.parent / "manifest.json").read_text())
        if self.manifest.get("schema") != SCHEMA or self.manifest.get("status") != "sealed":
            raise ValueError("unsupported or unsealed census")
        if file_digest(self.path) != self.manifest["outputs"]["census.sqlite"]["sha256"]:
            raise SourceDrift("census digest mismatch")
        self.connection = readonly(self.path)
        self._verified_files: dict[str, dict] = {}

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @staticmethod
    def _decoded(row):
        result = dict(row)
        for key in list(result):
            if key.endswith("_json"):
                result[key[:-5]] = json.loads(result.pop(key))
        return result

    def iter_records(self) -> Iterator[dict]:
        for row in self.connection.execute("SELECT * FROM records ORDER BY record_id"):
            yield self._decoded(row)

    def iter_sources(self, record_id: str | None = None) -> Iterator[dict]:
        sql = "SELECT * FROM sources"
        args = ()
        if record_id is not None:
            sql += " WHERE record_id=?"
            args = (record_id,)
        for row in self.connection.execute(sql + " ORDER BY record_id,page_number,source_id", args):
            result = self._decoded(row)
            result["images"] = [self._decoded(r) for r in self.connection.execute(
                "SELECT path,sha256,status,byte_size,origin FROM images WHERE source_id=? ORDER BY path",
                (result["source_id"],))]
            yield result

    def iter_evidence(self, source_id: str, claim_kind: str | None = None) -> Iterator[dict]:
        sql = "SELECT * FROM evidence WHERE source_id=?"
        args = [source_id]
        if claim_kind is not None:
            sql += " AND claim_kind=?"
            args.append(claim_kind)
        for row in self.connection.execute(sql + " ORDER BY evidence_id", args):
            yield self._decoded(row)

    def read_evidence(self, evidence_id: str) -> dict:
        row = self.connection.execute("SELECT * FROM evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        if row["payload_sha256"]:
            payload = self.connection.execute("SELECT body FROM payloads WHERE sha256=?", (row["payload_sha256"],)).fetchone()
            data = zlib.decompress(payload[0])
        else:
            loc = json.loads(row["locator_json"])
            if loc["kind"] == "sqlite":
                pin = self.manifest["source_database"]
                path = Path(pin["path"])
                check_database(path, pin["stat"])
                with closing(readonly(path)) as c:
                    # Identifiers originate only from the builder's schema introspection.
                    table, key = loc["table"], loc["key"]
                    if not all(s.replace("_", "").isalnum() for s in (table, key)):
                        raise ValueError("invalid evidence selector")
                    raw = c.execute(f'SELECT * FROM "{table}" WHERE "{key}"=?', (loc["value"],)).fetchone()
                check_database(path, pin["stat"])
                if raw is None:
                    raise SourceDrift("referenced canonical row missing")
                data = encoded(dict(raw))
            elif loc["kind"] == "jsonl":
                path = Path(loc["path"])
                current = stat_identity(path)
                if self._verified_files.get(str(path)) != current:
                    if file_digest(path) != loc["file_sha256"]:
                        raise SourceDrift(f"external evidence changed: {path}")
                    self._verified_files[str(path)] = current
                with path.open("rb") as f:
                    f.seek(loc["offset"])
                    data = encoded(json.loads(f.read(loc["length"])))
                if stat_identity(path) != current:
                    raise SourceDrift(f"external evidence changed during read: {path}")
            else:
                raise ValueError("unsupported evidence locator")
        if digest(data) != row["row_sha256"]:
            raise SourceDrift(f"evidence digest mismatch: {evidence_id}")
        return json.loads(data)
