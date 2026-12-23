"""TEST ONLY: approve invented transport fixtures, never corpus candidates."""
import json
from pathlib import Path

import foipop_compact_projection as compact
from foipop_seal_issuer import APPROVAL_SCHEMA, approval_for


def approve_fixture(manifest):
    manifest = Path(manifest)
    batch = compact.json_file(manifest)
    approved = []
    for entry in batch["records"]:
        def read(field):
            return compact.json_file(manifest.parent / entry[field + "_path"]) if entry.get(field + "_path") else None
        approved.append(approval_for(read("root"), compact.record_metadata(entry.get("metadata", {})),
                                    read("provenance"), read("seal_context")))
    path = manifest.parent / "synthetic-approvals.json"
    path.write_bytes(compact.encoded(dict(schema=APPROVAL_SCHEMA,
        input_generation_sha256=batch["input_generation_sha256"], records=approved)))
    return dict(seal_approval_registry=path, seal_approval_sha256=compact.file_digest(path))
