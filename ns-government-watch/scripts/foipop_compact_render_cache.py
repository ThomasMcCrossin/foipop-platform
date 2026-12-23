"""Local, disposable success checkpoints and safe render-failure shells."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from html import escape
from pathlib import Path

from foipop_public_notices import warning_search_text, warning_text


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def render_fingerprint(root, artifact_api, stylesheet):
    package = root / "record-artifacts"
    paths = [Path(__file__), Path(artifact_api.__file__), stylesheet,
             *package.glob("*.json"), *package.glob("src/*.ts"), *package.glob("dist/*.js")]
    return digest({str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))})


def valid_render(rendered, root, expected_text, expected_html):
    if not isinstance(rendered, dict) or set(rendered) != {"html", "text", "json"} or any(not isinstance(v, str) for v in rendered.values()):
        return False
    # Exact canonical bytes also reject duplicate-key/ignored JSON text channels.
    return (rendered["json"] == canonical(root) + "\n" and rendered["text"] == expected_text
            and rendered["html"] == expected_html)


def checkpoint_render(cache, key, root, artifact_api, stylesheet_url, *, metadata=None, datasets=None,
                      related_releases=None, page_scans=None):
    """Call only after current identity/redaction/provenance validation.

    Atomic success checkpoints survive an interrupted projection. A checksum in
    the same mutable cache is NOT render authority. Independently derive HTML
    with the pinned trusted renderer and text with the deterministic accessor.
    This intentionally gives up cached HTML CPU savings until an independent
    render-receipt authority exists. The renderer/toolchain remains trusted.
    """
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache.chmod(0o700)
    expected_text = artifact_api.artifact_text(root)
    render_options = {"stylesheet_url": stylesheet_url}
    if metadata is not None:
        render_options["metadata"] = metadata
    if datasets:
        render_options["datasets"] = datasets
    if related_releases:
        render_options["related_releases"] = related_releases
    if page_scans:
        render_options["page_scans"] = page_scans
    expected_html = artifact_api.render_html(root, **render_options)
    path = cache / f"{key}.json"
    if path.exists():
        try:
            saved = json.loads(path.read_text())
            payload = saved["payload"]
            if saved["sha256"] == digest(payload) and payload["key"] == key and payload["record_id"] == root["record_id"] and valid_render(payload["rendered"], root, expected_text, expected_html):
                return payload["rendered"], True
        except (ValueError, KeyError, OSError):
            pass
    rendered = artifact_api.render_record(root, **render_options)
    if not valid_render(rendered, root, expected_text, expected_html):
        raise ValueError("renderer output identity/content mismatch")
    payload = {"key": key, "record_id": root["record_id"], "rendered": rendered}
    with tempfile.NamedTemporaryFile(dir=cache, prefix=key, delete=False) as stream:
        pending = Path(stream.name)
        stream.write((canonical({"payload": payload, "sha256": digest(payload)}) + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(path)
    return rendered, False


def failed_render_shell(root, metadata):
    """No blocks, provenance, crops or exception text are emitted on failure."""
    reason = "The extracted content could not be built. Use the official source while this record is repaired."
    warnings = list(dict.fromkeys(w for q in [root["quality"], *(b["quality"] for b in root["blocks"])]
                                  for w in q["public_warning"]))
    def redacted(value):
        if isinstance(value, dict):
            return value.get("kind") == "redaction" or value.get("state") == "redacted" or any(redacted(v) for v in value.values())
        return isinstance(value, list) and any(redacted(v) for v in value)
    if redacted(root["blocks"]):
        warnings.append("redaction_present")
    residuals = [{"block_id": None, "reason": r["reason"], "evidence_refs": []} for r in root["residuals"]]
    shell = {**root, "blocks": [], "provenance_ref": None, "aliases": {},
             "quality": {**root["quality"], "status": "unresolved",
                         "public_warning": list(dict.fromkeys([*warnings, "reader_text_unavailable"]))},
             "residuals": [*residuals, {"block_id": None, "reason": reason, "evidence_refs": []}]}
    shell["artifact_version"] = digest({k: v for k, v in shell.items() if k != "artifact_version"})
    title = escape(metadata["title"] or root["record_id"])
    links = "".join(f'<p><a href="{escape(root[k], quote=True)}">{label}</a></p>'
                    for k, label in (("official_source_url", "Official source"), ("official_pdf_url", "Official PDF")) if root[k])
    text = "\n".join([root["record_id"], *metadata.values(), root["official_source_url"] or "",
                      root["official_pdf_url"] or "", *warning_search_text(shell["quality"]["public_warning"]),
                      *(r["reason"] for r in residuals)])
    html = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title></head><body><main id="record"><h1>{title}</h1>{links}'
    # Warning codes go through the shared host vocabulary; residual reasons are host-authored adapter text.
    notices = dict.fromkeys(warning_text(w) for w in shell["quality"]["public_warning"])
    html += "".join(f"<p>{escape(n)}</p>" for n in notices)
    html += "".join(f"<p>{escape(r)}</p>" for r in dict.fromkeys([*(r["reason"] for r in residuals), reason]))
    html += f'<p>OCR quality: {escape(root["quality"]["ocr_quality"])}. Confidence: {escape(root["quality"]["confidence_bucket"])}.</p></main></body></html>\n'
    return shell, {"html": html, "text": text + "\n", "json": canonical(shell) + "\n"}
