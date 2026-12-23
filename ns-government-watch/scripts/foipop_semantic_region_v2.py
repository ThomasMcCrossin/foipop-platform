"""Deterministic, source-bound contracts for FOIPOP semantic-region work."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REGION_KINDS = ("text", "table", "chart", "diagram", "visual")
PROMPT_VERSION = "semantic-region-v2"
MAX_EVIDENCE_BYTES = 65_536
MAX_REGIONS_PER_PAGE = 12

_DIGEST_CHARS = frozenset("0123456789abcdef")
_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
_SCHEMA_BASE = "https://nsfoi.local/schemas/"
_SCHEMA_DEPENDENCIES = {
    "text_v2.schema.json": ("promotion_bundle_v2.schema.json",),
    "table_v2.schema.json": ("promotion_bundle_v2.schema.json",),
    "chart_v2.schema.json": ("promotion_bundle_v2.schema.json",),
    "diagram_v2.schema.json": ("promotion_bundle_v2.schema.json",),
    "visual_v2.schema.json": ("promotion_bundle_v2.schema.json",),
}
_ANCHOR_SEAL = object()


@dataclass(frozen=True, slots=True)
class _FrozenDeclaration(Mapping[str, Any]):
    """Process-local trusted anchor; workers receive only thawed JSON copies."""

    _kind: str
    _canonical: str
    anchor_sha256: str
    _seal: object = field(repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return json.loads(self._canonical)

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __len__(self) -> int:
        return len(self.to_dict())


class FrozenPage(_FrozenDeclaration):
    """Trusted immutable page declaration minted by :func:`freeze_page`."""


class FrozenRegion(_FrozenDeclaration):
    """Trusted immutable region declaration minted by layout materialization."""


def _mint_anchor(
    anchor_type: type[_FrozenDeclaration],
    kind: str,
    declaration: dict[str, Any],
) -> _FrozenDeclaration:
    canonical = canonical_json(declaration)
    return anchor_type(
        kind,
        canonical,
        sha256_bytes(canonical.encode("utf-8")),
        _ANCHOR_SEAL,
    )


def _thaw_anchor(
    anchor: Any,
    anchor_type: type[_FrozenDeclaration],
    kind: str,
    label: str,
) -> dict[str, Any]:
    if not isinstance(anchor, anchor_type) or anchor._seal is not _ANCHOR_SEAL:
        raise ValueError(f"{label} must be a trusted immutable anchor")
    if anchor._kind != kind:
        raise ValueError(f"{label} kind mismatch")
    try:
        declaration = json.loads(anchor._canonical)
    except json.JSONDecodeError as error:
        raise ValueError(f"{label} canonical declaration is invalid") from error
    if not isinstance(declaration, dict):
        raise ValueError(f"{label} declaration must be an object")
    canonical = canonical_json(declaration)
    if canonical != anchor._canonical:
        raise ValueError(f"{label} declaration is not canonical")
    if sha256_bytes(canonical.encode("utf-8")) != anchor.anchor_sha256:
        raise ValueError(f"{label} anchor digest mismatch")
    return declaration


def canonical_json(value: Any) -> str:
    """Serialize JSON data deterministically and reject non-finite numbers."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: str | Path) -> str:
    artifact = Path(path)
    if not artifact.is_file():
        raise ValueError("artifact must be a regular file")
    digest = hashlib.sha256()
    with artifact.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_copy(value: Any) -> Any:
    return json.loads(canonical_json(value))


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _exact_keys(value: dict[str, Any], keys: set[str], label: str) -> None:
    if set(value) != keys:
        raise ValueError(f"{label} has invalid fields")


def _required_keys(value: dict[str, Any], required: set[str], allowed: set[str], label: str) -> None:
    if not required <= set(value) or set(value) - allowed:
        raise ValueError(f"{label} has invalid fields")


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _positive_int(value: Any, label: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    if maximum is not None and value > maximum:
        raise ValueError(f"{label} exceeds its maximum")
    return value


def _digest(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or set(value) - _DIGEST_CHARS
    ):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _scalar(value: Any, label: str) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
        return value
    raise ValueError(f"{label} must be a JSON scalar")


def _bind_file(path: str | Path, supplied_digest: str | None, label: str) -> dict[str, str]:
    artifact = Path(path).resolve(strict=True)
    actual = sha256_file(artifact)
    if supplied_digest is not None and _digest(supplied_digest, f"{label} digest") != actual:
        raise ValueError(f"{label} artifact digest mismatch")
    return {"path": str(artifact), "sha256": actual}


def _validate_file(binding: Any, label: str) -> dict[str, str]:
    value = _object(binding, label)
    _exact_keys(value, {"path", "sha256"}, label)
    expected = _digest(value["sha256"], f"{label} digest")
    if sha256_file(value["path"]) != expected:
        raise ValueError(f"{label} artifact drift")
    return value


def _bind_prompt(
    path: str | Path,
    version: str,
    supplied_digest: str | None,
) -> dict[str, str]:
    artifact = _bind_file(path, supplied_digest, "prompt")
    if Path(artifact["path"]).stat().st_size > MAX_EVIDENCE_BYTES:
        raise ValueError("prompt artifact exceeds evidence byte limit")
    return {"version": _string(version, "prompt version"), **artifact}


def _validate_prompt(binding: Any) -> dict[str, str]:
    value = _object(binding, "prompt binding")
    _exact_keys(value, {"version", "path", "sha256"}, "prompt binding")
    _string(value["version"], "prompt version")
    _validate_file({"path": value["path"], "sha256": value["sha256"]}, "prompt")
    if Path(value["path"]).stat().st_size > MAX_EVIDENCE_BYTES:
        raise ValueError("prompt artifact exceeds evidence byte limit")
    return value


def _bind_schema(
    path: str | Path,
    schema_id: str,
    supplied_digest: str | None,
) -> dict[str, Any]:
    expected_name = _string(schema_id, "schema id")
    artifact = _bind_file(path, supplied_digest, "output schema")
    if Path(artifact["path"]).name != expected_name:
        raise ValueError("output schema path does not match schema id")
    try:
        schema = json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("output schema artifact is not valid JSON") from error
    if schema.get("$schema") != _SCHEMA_DRAFT:
        raise ValueError("output schema is not Draft 2020-12")
    if schema.get("$id") != _SCHEMA_BASE + expected_name:
        raise ValueError("output schema $id does not match schema id")
    dependencies: list[dict[str, str]] = []
    for dependency_id in _SCHEMA_DEPENDENCIES.get(expected_name, ()):
        dependency_path = Path(artifact["path"]).parent / dependency_id
        dependency = _bind_file(dependency_path, None, "schema dependency")
        try:
            dependency_schema = json.loads(
                Path(dependency["path"]).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("schema dependency is not valid JSON") from error
        if dependency_schema.get("$schema") != _SCHEMA_DRAFT:
            raise ValueError("schema dependency is not Draft 2020-12")
        if dependency_schema.get("$id") != _SCHEMA_BASE + dependency_id:
            raise ValueError("schema dependency $id does not match filename")
        dependencies.append({"id": dependency_id, **dependency})
    digest_input = {
        "primary": {"id": expected_name, "sha256": artifact["sha256"]},
        "dependencies": [
            {"id": item["id"], "sha256": item["sha256"]}
            for item in dependencies
        ],
    }
    return {
        "id": expected_name,
        **artifact,
        "dependencies": dependencies,
        "bundle_sha256": sha256_bytes(
            canonical_json(digest_input).encode("utf-8")
        ),
    }


def _validate_schema(binding: Any, expected_id: str) -> dict[str, Any]:
    value = _object(binding, "output schema binding")
    _exact_keys(
        value,
        {"id", "path", "sha256", "dependencies", "bundle_sha256"},
        "output schema binding",
    )
    if value["id"] != expected_id:
        raise ValueError("unexpected output schema id")
    _digest(value["bundle_sha256"], "schema bundle digest")
    rebound = _bind_schema(value["path"], value["id"], value["sha256"])
    if value != rebound:
        raise ValueError("output schema binding mismatch")
    return value


def _page_binding_payload(page: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_id": page["record_id"],
        "asset_id": page["asset_id"],
        "page_id": page["page_id"],
        "page_number": page["page_number"],
        "page_width": page["page_width"],
        "page_height": page["page_height"],
        "source_image_sha256": page["source_image_sha256"],
    }


def _page_binding_sha256(page: dict[str, Any]) -> str:
    return sha256_bytes(
        canonical_json(_page_binding_payload(page)).encode("utf-8")
    )


def freeze_page(
    record_id: str,
    asset_id: str,
    page_number: int,
    page_width: int,
    page_height: int,
    source_image_path: str | Path,
    *,
    page_id: str | None = None,
) -> FrozenPage:
    """Bind one canonical page identity to actual source-image bytes."""
    _string(record_id, "record_id")
    _string(asset_id, "asset_id")
    _positive_int(page_number, "page_number")
    _positive_int(page_width, "page_width")
    _positive_int(page_height, "page_height")
    canonical_page_id = f"page:{asset_id}:p{page_number:04d}"
    if page_id is not None and page_id != canonical_page_id:
        raise ValueError("explicit page_id does not match canonical page id")
    source = _bind_file(source_image_path, None, "source image")
    page = {
        "record_id": record_id,
        "asset_id": asset_id,
        "page_id": canonical_page_id,
        "page_number": page_number,
        "page_width": page_width,
        "page_height": page_height,
        "source_image_path": source["path"],
        "source_image_sha256": source["sha256"],
    }
    page["page_binding_sha256"] = _page_binding_sha256(page)
    return _mint_anchor(FrozenPage, "page", page)


def validate_page_declaration(
    page: FrozenPage,
    *,
    source_path: str | Path | None = None,
) -> dict[str, Any]:
    page = _thaw_anchor(page, FrozenPage, "page", "page declaration")
    return _validate_page_value(page, source_path=source_path)


def _validate_page_value(
    page: Any,
    *,
    source_path: str | Path | None = None,
) -> dict[str, Any]:
    page = _object(page, "embedded page declaration")
    keys = {
        "record_id",
        "asset_id",
        "page_id",
        "page_number",
        "page_width",
        "page_height",
        "source_image_path",
        "source_image_sha256",
        "page_binding_sha256",
    }
    _exact_keys(page, keys, "embedded page declaration")
    _string(page["record_id"], "record_id")
    _string(page["asset_id"], "asset_id")
    _positive_int(page["page_number"], "page_number")
    _positive_int(page["page_width"], "page_width")
    _positive_int(page["page_height"], "page_height")
    canonical_page_id = f"page:{page['asset_id']}:p{page['page_number']:04d}"
    if page["page_id"] != canonical_page_id:
        raise ValueError("page_id is not canonical")
    stored_path = Path(page["source_image_path"]).resolve(strict=True)
    if source_path is not None and Path(source_path).resolve(strict=True) != stored_path:
        raise ValueError("source image path mismatch")
    source = {"path": str(stored_path), "sha256": page["source_image_sha256"]}
    _validate_file(source, "source image")
    if page["page_binding_sha256"] != _page_binding_sha256(page):
        raise ValueError("page declaration binding mismatch")
    return page


def compile_layout_assignment(
    page: FrozenPage,
    *,
    source_image_path: str | Path | None = None,
    prompt_path: str | Path,
    schema_path: str | Path,
    prompt_version: str = PROMPT_VERSION,
    prompt_digest: str | None = None,
    output_schema_id: str = "layout_v2.schema.json",
    output_schema_digest: str | None = None,
) -> dict[str, Any]:
    """Compile one image-only layout input; OCR candidates are never included."""
    page_anchor = page
    page = validate_page_declaration(
        page_anchor,
        source_path=source_image_path,
    )
    return {
        "schema": "layout-assignment-v2",
        "assignment_id": (
            f"layout:{page['page_id']}:{page_anchor.anchor_sha256[:16]}"
        ),
        "record_id": page["record_id"],
        "asset_id": page["asset_id"],
        "page_id": page["page_id"],
        "page_number": page["page_number"],
        "page_width": page["page_width"],
        "page_height": page["page_height"],
        "page_anchor_sha256": page_anchor.anchor_sha256,
        "page_binding_sha256": page["page_binding_sha256"],
        "image": {
            "path": page["source_image_path"],
            "sha256": page["source_image_sha256"],
        },
        "prompt": _bind_prompt(prompt_path, prompt_version, prompt_digest),
        "output_schema": _bind_schema(
            schema_path,
            output_schema_id,
            output_schema_digest,
        ),
    }


def _validate_layout_assignment(
    assignment: Any,
    page_anchor: FrozenPage,
) -> dict[str, Any]:
    trusted_page = validate_page_declaration(page_anchor)
    value = _object(assignment, "layout assignment")
    keys = {
        "schema",
        "assignment_id",
        "record_id",
        "asset_id",
        "page_id",
        "page_number",
        "page_width",
        "page_height",
        "page_anchor_sha256",
        "page_binding_sha256",
        "image",
        "prompt",
        "output_schema",
    }
    _exact_keys(value, keys, "layout assignment")
    if value["schema"] != "layout-assignment-v2":
        raise ValueError("layout assignment schema mismatch")
    _string(value["record_id"], "record_id")
    _string(value["asset_id"], "asset_id")
    _positive_int(value["page_number"], "page_number")
    _positive_int(value["page_width"], "page_width")
    _positive_int(value["page_height"], "page_height")
    expected_page_id = f"page:{value['asset_id']}:p{value['page_number']:04d}"
    if value["page_id"] != expected_page_id:
        raise ValueError("layout assignment page identity mismatch")
    expected_assignment_id = (
        f"layout:{expected_page_id}:{page_anchor.anchor_sha256[:16]}"
    )
    if value["assignment_id"] != expected_assignment_id:
        raise ValueError("layout assignment mapping mismatch")
    expected_page_binding = _page_binding_sha256(
        {
            "record_id": value["record_id"],
            "asset_id": value["asset_id"],
            "page_id": value["page_id"],
            "page_number": value["page_number"],
            "page_width": value["page_width"],
            "page_height": value["page_height"],
            "source_image_sha256": value["image"]["sha256"],
        }
    )
    if value["page_binding_sha256"] != expected_page_binding:
        raise ValueError("layout page binding mismatch")
    trusted_identity = {
        "record_id": trusted_page["record_id"],
        "asset_id": trusted_page["asset_id"],
        "page_id": trusted_page["page_id"],
        "page_number": trusted_page["page_number"],
        "page_width": trusted_page["page_width"],
        "page_height": trusted_page["page_height"],
        "page_anchor_sha256": page_anchor.anchor_sha256,
        "page_binding_sha256": trusted_page["page_binding_sha256"],
        "image": {
            "path": trusted_page["source_image_path"],
            "sha256": trusted_page["source_image_sha256"],
        },
    }
    observed_identity = {key: value[key] for key in trusted_identity}
    if observed_identity != trusted_identity:
        raise ValueError("layout assignment differs from trusted page")
    _validate_file(value["image"], "source image")
    _validate_prompt(value["prompt"])
    _validate_schema(value["output_schema"], "layout_v2.schema.json")
    return value


def validate_box(box: Any) -> tuple[float, float, float, float]:
    if (
        not isinstance(box, (list, tuple))
        or len(box) != 4
        or any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in box)
    ):
        raise ValueError("box must be four JSON numbers")
    values = tuple(float(item) for item in box)
    x, y, width, height = values
    if any(not math.isfinite(item) for item in values) or width <= 0 or height <= 0:
        raise ValueError("box must be finite with positive dimensions")
    if x < 0 or y < 0 or x + width > 1 or y + height > 1:
        raise ValueError("box is outside normalized page bounds")
    return values


def bind_crop(page: FrozenPage, box: Any, crop_path: str | Path) -> dict[str, Any]:
    page_anchor = page
    page = validate_page_declaration(page_anchor)
    coordinates = list(validate_box(box))
    crop = _bind_file(crop_path, None, "crop")
    crop_identity = sha256_bytes(
        canonical_json(
            {
                "page_anchor_sha256": page_anchor.anchor_sha256,
                "coordinates": coordinates,
                "crop_sha256": crop["sha256"],
            }
        ).encode("utf-8")
    )
    return {
        "crop_id": f"crop:{page['page_id']}:{crop_identity[:24]}",
        "coordinates": coordinates,
        "crop_path": crop["path"],
        "crop_sha256": crop["sha256"],
        "source_page": _json_copy(page),
        "source_page_anchor_sha256": page_anchor.anchor_sha256,
    }


def _validate_crop(crop: Any) -> dict[str, Any]:
    value = _object(crop, "crop binding")
    keys = {
        "crop_id",
        "coordinates",
        "crop_path",
        "crop_sha256",
        "source_page",
        "source_page_anchor_sha256",
    }
    _exact_keys(value, keys, "crop binding")
    coordinates = list(validate_box(value["coordinates"]))
    crop_file = {"path": value["crop_path"], "sha256": value["crop_sha256"]}
    _validate_file(crop_file, "crop")
    page = _validate_page_value(value["source_page"])
    expected_page_anchor = sha256_bytes(
        canonical_json(page).encode("utf-8")
    )
    if value["source_page_anchor_sha256"] != expected_page_anchor:
        raise ValueError("crop source page anchor mismatch")
    identity = sha256_bytes(
        canonical_json(
            {
                "page_anchor_sha256": value["source_page_anchor_sha256"],
                "coordinates": coordinates,
                "crop_sha256": value["crop_sha256"],
            }
        ).encode("utf-8")
    )
    if value["crop_id"] != f"crop:{page['page_id']}:{identity[:24]}":
        raise ValueError("crop identity mismatch")
    return value


def _region_binding_sha256(
    record_id: str,
    page_id: str,
    reading_order: int,
    kind: str,
    crop: dict[str, Any],
) -> str:
    return sha256_bytes(
        canonical_json(
            {
                "record_id": record_id,
                "page_id": page_id,
                "page_anchor_sha256": crop["source_page_anchor_sha256"],
                "reading_order": reading_order,
                "kind": kind,
                "coordinates": crop["coordinates"],
                "crop_id": crop["crop_id"],
                "crop_sha256": crop["crop_sha256"],
            }
        ).encode("utf-8")
    )


def validate_layout_worker_result(
    result: dict[str, Any],
    assignment: dict[str, Any],
    page_anchor: FrozenPage,
) -> dict[str, Any]:
    assignment = _validate_layout_assignment(assignment, page_anchor)
    result = _object(result, "layout worker result")
    _exact_keys(result, {"schema", "assignment_id", "payload"}, "layout worker result")
    if result["schema"] != "layout-result-v2":
        raise ValueError("layout result schema mismatch")
    if result["assignment_id"] != assignment["assignment_id"]:
        raise ValueError("layout result assignment mismatch")
    payload = _object(result["payload"], "layout payload")
    _exact_keys(payload, {"regions"}, "layout payload")
    regions = payload["regions"]
    if not isinstance(regions, list) or not regions:
        raise ValueError("layout regions must be a non-empty array")
    if len(regions) > MAX_REGIONS_PER_PAGE:
        raise ValueError("layout result exceeds 12 regions")
    orders: list[int] = []
    proposal_ids: list[str] = []
    for region in regions:
        region = _object(region, "layout region")
        _exact_keys(
            region,
            {"proposal_id", "kind", "box", "reading_order"},
            "layout region",
        )
        proposal_ids.append(_string(region["proposal_id"], "proposal_id"))
        if region["kind"] not in REGION_KINDS:
            raise ValueError("unsupported layout region kind")
        validate_box(region["box"])
        orders.append(_positive_int(region["reading_order"], "reading_order"))
    if len(orders) != len(set(orders)):
        raise ValueError("reading orders must be unique")
    if len(proposal_ids) != len(set(proposal_ids)):
        raise ValueError("proposal IDs must be unique")
    return _json_copy(result)


def materialize_regions(
    page: FrozenPage,
    assignment: dict[str, Any],
    result: dict[str, Any],
    crops: dict[str, str | Path],
) -> list[FrozenRegion]:
    """Attach code-owned page/region/crop identity to one layout proposal."""
    page_anchor = page
    page = validate_page_declaration(page_anchor)
    assignment = _validate_layout_assignment(assignment, page_anchor)
    page_projection = {
        "record_id": assignment["record_id"],
        "asset_id": assignment["asset_id"],
        "page_id": assignment["page_id"],
        "page_number": assignment["page_number"],
        "page_width": assignment["page_width"],
        "page_height": assignment["page_height"],
        "page_anchor_sha256": assignment["page_anchor_sha256"],
        "source_image_path": assignment["image"]["path"],
        "source_image_sha256": assignment["image"]["sha256"],
        "page_binding_sha256": assignment["page_binding_sha256"],
    }
    if {**page, "page_anchor_sha256": page_anchor.anchor_sha256} != page_projection:
        raise ValueError("layout assignment is not bound to this page")
    validated = validate_layout_worker_result(
        result,
        assignment,
        page_anchor,
    )
    regions = validated["payload"]["regions"]
    proposal_ids = {region["proposal_id"] for region in regions}
    if not isinstance(crops, dict) or set(crops) != proposal_ids:
        raise ValueError("crop mapping must exactly match proposed regions")
    output: list[FrozenRegion] = []
    for ordinal, region in enumerate(
        sorted(regions, key=lambda item: item["reading_order"]),
        1,
    ):
        crop = bind_crop(
            page_anchor,
            region["box"],
            crops[region["proposal_id"]],
        )
        materialized = {
            "region_id": f"region:{page['page_id']}:r{ordinal:04d}",
            "record_id": page["record_id"],
            "page_id": page["page_id"],
            "reading_order": ordinal,
            "kind": region["kind"],
            "box": crop["coordinates"],
            "crop": crop,
        }
        materialized["region_binding_sha256"] = _region_binding_sha256(
            materialized["record_id"],
            materialized["page_id"],
            materialized["reading_order"],
            materialized["kind"],
            crop,
        )
        output.append(_mint_anchor(FrozenRegion, "region", materialized))
    return output


def _validate_region(region: FrozenRegion) -> dict[str, Any]:
    value = _thaw_anchor(
        region,
        FrozenRegion,
        "region",
        "region declaration",
    )
    keys = {
        "region_id",
        "region_binding_sha256",
        "record_id",
        "page_id",
        "reading_order",
        "kind",
        "box",
        "crop",
    }
    _exact_keys(value, keys, "region")
    _string(value["record_id"], "record_id")
    _string(value["page_id"], "page_id")
    order = _positive_int(value["reading_order"], "reading_order")
    if value["region_id"] != f"region:{value['page_id']}:r{order:04d}":
        raise ValueError("region identity mismatch")
    if value["kind"] not in REGION_KINDS:
        raise ValueError("unsupported specialist kind")
    crop = _validate_crop(value["crop"])
    source_page = crop["source_page"]
    if (
        source_page["record_id"] != value["record_id"]
        or source_page["page_id"] != value["page_id"]
    ):
        raise ValueError("region record/page binding mismatch")
    if list(validate_box(value["box"])) != crop["coordinates"]:
        raise ValueError("region geometry mismatch")
    expected_binding = _region_binding_sha256(
        value["record_id"],
        value["page_id"],
        order,
        value["kind"],
        crop,
    )
    if value["region_binding_sha256"] != expected_binding:
        raise ValueError("region binding mismatch")
    return value


def bind_candidates(candidates: list[dict[str, Any]], region_id: str) -> list[dict[str, str]]:
    if not isinstance(candidates, list) or len(candidates) > 3:
        raise ValueError("at most three candidates are allowed")
    _string(region_id, "region_id")
    output: list[dict[str, str]] = []
    for ordinal, candidate in enumerate(candidates, 1):
        candidate = _object(candidate, "candidate")
        text = _string(candidate.get("text"), "candidate text")
        binding = sha256_bytes(
            canonical_json(
                {"region_id": region_id, "ordinal": ordinal, "text": text}
            ).encode("utf-8")
        )
        output.append(
            {
                "candidate_id": f"candidate-{chr(64 + ordinal)}",
                "text": text,
                "binding_sha256": binding,
            }
        )
    return output


def _validate_candidates(candidates: Any, region_id: str) -> list[dict[str, str]]:
    if not isinstance(candidates, list) or len(candidates) > 3:
        raise ValueError("candidate evidence is invalid")
    source = [{"text": _object(value, "candidate").get("text")} for value in candidates]
    expected = bind_candidates(source, region_id)
    if candidates != expected:
        raise ValueError("candidate binding mismatch")
    return candidates


def bind_context(context: dict[str, Any] | None, record_id: str) -> dict[str, Any]:
    _string(record_id, "record_id")
    if context is None:
        return {
            "record_id": record_id,
            "same_record": True,
            "previous": [],
            "next": [],
        }
    context = _object(context, "context")
    if context.get("record_id") != record_id or context.get("same_record") is not True:
        raise ValueError("context must be explicitly same-record")
    output: dict[str, Any] = {
        "record_id": record_id,
        "same_record": True,
        "previous": [],
        "next": [],
    }
    for direction in ("previous", "next"):
        snippets = context.get(direction, [])
        if not isinstance(snippets, list) or len(snippets) > 1:
            raise ValueError("context allows one snippet in each direction")
        output[direction] = [
            _string(snippet, f"{direction} context") for snippet in snippets
        ]
    return output


def _bind_context_crop(
    context_crop: dict[str, Any] | None,
    record_id: str,
) -> dict[str, str] | None:
    if context_crop is None:
        return None
    value = _object(context_crop, "context crop")
    required = {"record_id", "page_id", "purpose", "crop_path"}
    if not required <= set(value):
        raise ValueError("context crop is incomplete")
    if value["record_id"] != record_id:
        raise ValueError("context crop must be same-record")
    purpose = value["purpose"]
    if purpose not in ("previous", "next", "overview"):
        raise ValueError("context crop purpose is invalid")
    crop = _bind_file(value["crop_path"], value.get("crop_sha256"), "context crop")
    return {
        "record_id": record_id,
        "page_id": _string(value["page_id"], "context crop page_id"),
        "purpose": purpose,
        "crop_path": crop["path"],
        "crop_sha256": crop["sha256"],
    }


def _validate_context_crop(value: Any, record_id: str) -> dict[str, str] | None:
    if value is None:
        return None
    binding = _object(value, "context crop binding")
    keys = {"record_id", "page_id", "purpose", "crop_path", "crop_sha256"}
    _exact_keys(binding, keys, "context crop binding")
    rebound = _bind_context_crop(binding, record_id)
    if rebound != binding:
        raise ValueError("context crop binding mismatch")
    return binding


def _evidence_view(assignment: dict[str, Any]) -> dict[str, Any]:
    evidence = _json_copy(assignment)
    evidence["crop"].pop("crop_path")
    evidence["crop"]["source_page"].pop("source_image_path")
    if evidence["context_crop"] is not None:
        evidence["context_crop"].pop("crop_path")
    return evidence


def _schema_artifact_bytes(binding: dict[str, Any]) -> int:
    return Path(binding["path"]).stat().st_size + sum(
        Path(dependency["path"]).stat().st_size
        for dependency in binding["dependencies"]
    )


def _enforce_specialist_evidence_limit(assignment: dict[str, Any]) -> None:
    encoded_bytes = len(
        canonical_json(_evidence_view(assignment)).encode("utf-8")
    )
    artifact_bytes = (
        Path(assignment["prompt"]["path"]).stat().st_size
        + _schema_artifact_bytes(assignment["output_schema"])
    )
    if encoded_bytes + artifact_bytes > MAX_EVIDENCE_BYTES:
        raise ValueError("specialist non-image evidence exceeds 65536 bytes")


def compile_specialist_assignment(
    region: FrozenRegion,
    *,
    candidates: list[dict[str, Any]] | None = None,
    context: dict[str, Any] | None = None,
    context_crop: dict[str, Any] | None = None,
    prompt_path: str | Path,
    schema_path: str | Path,
    prompt_version: str = PROMPT_VERSION,
    prompt_digest: str | None = None,
    output_schema_id: str | None = None,
    output_schema_digest: str | None = None,
) -> dict[str, Any]:
    """Compile one same-record semantic-region specialist assignment."""
    region_anchor = region
    region = _validate_region(region_anchor)
    kind = region["kind"]
    schema_id = output_schema_id or f"{kind}_v2.schema.json"
    if schema_id != f"{kind}_v2.schema.json":
        raise ValueError("specialist schema does not match region kind")
    assignment = {
        "schema": "specialist-assignment-v2",
        "assignment_id": (
            f"specialist:{region['region_id']}:"
            f"{region_anchor.anchor_sha256[:16]}"
        ),
        "record_id": region["record_id"],
        "page_id": region["page_id"],
        "region_id": region["region_id"],
        "reading_order": region["reading_order"],
        "page_anchor_sha256": region["crop"]["source_page_anchor_sha256"],
        "region_anchor_sha256": region_anchor.anchor_sha256,
        "region_binding_sha256": region["region_binding_sha256"],
        "kind": kind,
        "crop": _json_copy(region["crop"]),
        "context_crop": _bind_context_crop(context_crop, region["record_id"]),
        "context": bind_context(context, region["record_id"]),
        "candidates": bind_candidates(candidates or [], region["region_id"]),
        "prompt": _bind_prompt(prompt_path, prompt_version, prompt_digest),
        "output_schema": _bind_schema(
            schema_path,
            schema_id,
            output_schema_digest,
        ),
    }
    _enforce_specialist_evidence_limit(assignment)
    return assignment


def _validate_specialist_assignment(
    assignment: Any,
    region_anchor: FrozenRegion,
) -> dict[str, Any]:
    trusted_region = _validate_region(region_anchor)
    value = _object(assignment, "specialist assignment")
    keys = {
        "schema",
        "assignment_id",
        "record_id",
        "page_id",
        "region_id",
        "reading_order",
        "page_anchor_sha256",
        "region_anchor_sha256",
        "region_binding_sha256",
        "kind",
        "crop",
        "context_crop",
        "context",
        "candidates",
        "prompt",
        "output_schema",
    }
    _exact_keys(value, keys, "specialist assignment")
    if value["schema"] != "specialist-assignment-v2":
        raise ValueError("specialist assignment schema mismatch")
    if value["kind"] not in REGION_KINDS:
        raise ValueError("unsupported specialist kind")
    _string(value["record_id"], "record_id")
    _string(value["page_id"], "page_id")
    _string(value["region_id"], "region_id")
    order = _positive_int(value["reading_order"], "reading_order")
    _digest(value["page_anchor_sha256"], "page anchor digest")
    _digest(value["region_anchor_sha256"], "region anchor digest")
    _digest(value["region_binding_sha256"], "region binding digest")
    expected_region_id = f"region:{value['page_id']}:r{order:04d}"
    if value["region_id"] != expected_region_id:
        raise ValueError("specialist region identity mismatch")
    expected_assignment_id = (
        f"specialist:{expected_region_id}:"
        f"{region_anchor.anchor_sha256[:16]}"
    )
    if value["assignment_id"] != expected_assignment_id:
        raise ValueError("specialist assignment mapping mismatch")
    crop = _validate_crop(value["crop"])
    trusted_identity = {
        "record_id": trusted_region["record_id"],
        "page_id": trusted_region["page_id"],
        "region_id": trusted_region["region_id"],
        "reading_order": trusted_region["reading_order"],
        "kind": trusted_region["kind"],
        "page_anchor_sha256": trusted_region["crop"][
            "source_page_anchor_sha256"
        ],
        "region_anchor_sha256": region_anchor.anchor_sha256,
        "region_binding_sha256": trusted_region["region_binding_sha256"],
        "crop": trusted_region["crop"],
    }
    observed_identity = {
        key: value[key] for key in trusted_identity
    }
    if observed_identity != trusted_identity:
        raise ValueError("specialist assignment differs from trusted region")
    source_page = crop["source_page"]
    if (
        source_page["record_id"] != value["record_id"]
        or source_page["page_id"] != value["page_id"]
    ):
        raise ValueError("specialist crop record/page mismatch")
    expected_region_binding = _region_binding_sha256(
        value["record_id"],
        value["page_id"],
        order,
        value["kind"],
        crop,
    )
    if value["region_binding_sha256"] != expected_region_binding:
        raise ValueError("specialist region binding mismatch")
    _validate_context_crop(value["context_crop"], value["record_id"])
    if bind_context(value["context"], value["record_id"]) != value["context"]:
        raise ValueError("context binding mismatch")
    _validate_candidates(value["candidates"], value["region_id"])
    _validate_prompt(value["prompt"])
    _validate_schema(value["output_schema"], f"{value['kind']}_v2.schema.json")
    _enforce_specialist_evidence_limit(value)
    return value


def _validate_redactions(value: Any, label: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    for observation in value:
        observation = _object(observation, "redaction")
        _required_keys(
            observation,
            {"path", "marker"},
            {"path", "marker", "description"},
            "redaction",
        )
        _string(observation["path"], "redaction path")
        _string(observation["marker"], "redaction marker")
        if "description" in observation:
            _string(observation["description"], "redaction description")


def _validate_uncertainties(value: Any, label: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    for observation in value:
        observation = _object(observation, "uncertainty")
        _required_keys(
            observation,
            {"path", "reason"},
            {"path", "reason", "observed_text"},
            "uncertainty",
        )
        _string(observation["path"], "uncertainty path")
        _string(observation["reason"], "uncertainty reason")
        if "observed_text" in observation:
            _string(observation["observed_text"], "uncertainty observed_text")


def _validate_observations(value: dict[str, Any]) -> None:
    _validate_redactions(value.get("redactions", []), "redactions")
    _validate_uncertainties(value.get("uncertainties", []), "uncertainties")


def _validate_text(payload: dict[str, Any]) -> None:
    allowed = {"kind", "blocks", "redactions", "uncertainties"}
    _required_keys(payload, {"kind", "blocks"}, allowed, "text payload")
    blocks = payload["blocks"]
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("text blocks must be a non-empty array")
    for block in blocks:
        block = _object(block, "text block")
        allowed_block = {
            "block_type",
            "text",
            "heading_level",
            "redactions",
            "uncertainties",
        }
        _required_keys(block, {"block_type", "text"}, allowed_block, "text block")
        if block["block_type"] not in (
            "heading",
            "paragraph",
            "list_item",
            "question",
            "answer",
        ):
            raise ValueError("unsupported text block type")
        _string(block["text"], "visible text")
        if block["block_type"] == "heading":
            if "heading_level" not in block:
                raise ValueError("heading block requires heading_level")
            _positive_int(block["heading_level"], "heading_level", maximum=6)
        elif "heading_level" in block:
            raise ValueError("non-heading block cannot carry heading_level")
        _validate_observations(block)
    _validate_observations(payload)


def _validate_table(payload: dict[str, Any]) -> None:
    allowed = {
        "kind", "title", "columns", "rows", "units", "footnotes",
        "relationships", "redactions", "uncertainties",
    }
    _required_keys(payload, {"kind", "columns", "rows"}, allowed, "table payload")
    if "title" in payload:
        _string(payload["title"], "table title")
    columns = payload["columns"]
    if not isinstance(columns, list) or not columns:
        raise ValueError("table columns must be a non-empty array")
    column_ids: list[str] = []
    for column in columns:
        column = _object(column, "table column")
        _required_keys(column, {"column_id", "label"}, {"column_id", "label", "unit"}, "table column")
        column_ids.append(_string(column["column_id"], "column_id"))
        _string(column["label"], "column label")
        if "unit" in column:
            _string(column["unit"], "column unit")
    if len(column_ids) != len(set(column_ids)):
        raise ValueError("table column IDs must be unique")
    rows = payload["rows"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("table rows must be a non-empty array")
    row_ids: list[str] = []
    for row in rows:
        row = _object(row, "table row")
        _required_keys(row, {"row_id", "cells"}, {"row_id", "row_label", "cells"}, "table row")
        row_ids.append(_string(row["row_id"], "row_id"))
        if "row_label" in row:
            _string(row["row_label"], "row label")
        cells = row["cells"]
        if not isinstance(cells, list) or not cells:
            raise ValueError("table cells must be a non-empty array")
        seen_cells: set[str] = set()
        for cell in cells:
            cell = _object(cell, "table cell")
            allowed_cell = {
                "column_id", "value", "raw_text", "unit", "rowspan", "colspan",
                "redactions", "uncertainties",
            }
            _required_keys(cell, {"column_id", "value"}, allowed_cell, "table cell")
            column_id = _string(cell["column_id"], "cell column_id")
            if column_id not in column_ids or column_id in seen_cells:
                raise ValueError("table cell column binding is invalid")
            seen_cells.add(column_id)
            _scalar(cell["value"], "cell value")
            for key in ("raw_text", "unit"):
                if key in cell:
                    _string(cell[key], f"cell {key}")
            for key in ("rowspan", "colspan"):
                if key in cell:
                    _positive_int(cell[key], key)
            _validate_observations(cell)
    if len(row_ids) != len(set(row_ids)):
        raise ValueError("table row IDs must be unique")
    units = payload.get("units", [])
    if not isinstance(units, list):
        raise ValueError("table units must be an array")
    for unit in units:
        unit = _object(unit, "table unit")
        _exact_keys(unit, {"scope", "label"}, "table unit")
        _string(unit["scope"], "unit scope")
        _string(unit["label"], "unit label")
    footnotes = payload.get("footnotes", [])
    if not isinstance(footnotes, list):
        raise ValueError("table footnotes must be an array")
    for footnote in footnotes:
        footnote = _object(footnote, "table footnote")
        _exact_keys(footnote, {"marker", "text"}, "table footnote")
        _string(footnote["marker"], "footnote marker")
        _string(footnote["text"], "footnote text")
    relationships = payload.get("relationships", [])
    if not isinstance(relationships, list):
        raise ValueError("table relationships must be an array")
    for relationship in relationships:
        relationship = _object(relationship, "table relationship")
        _exact_keys(relationship, {"kind", "source", "target"}, "table relationship")
        if relationship["kind"] not in ("merged_header", "rowspan", "colspan", "footnote"):
            raise ValueError("table relationship kind is invalid")
        _string(relationship["source"], "relationship source")
        _string(relationship["target"], "relationship target")
    _validate_observations(payload)


def _validate_chart(payload: dict[str, Any]) -> None:
    allowed = {
        "kind", "title", "axes", "legend", "series", "printed_values",
        "digitization_targets", "redactions", "uncertainties",
    }
    _required_keys(payload, {"kind", "title", "axes", "series"}, allowed, "chart payload")
    _string(payload["title"], "chart title")
    axes = payload["axes"]
    if not isinstance(axes, list) or not axes:
        raise ValueError("chart axes must be a non-empty array")
    axis_ids: list[str] = []
    for axis in axes:
        axis = _object(axis, "chart axis")
        _required_keys(axis, {"axis_id", "orientation", "label", "scale"}, {"axis_id", "orientation", "label", "scale", "unit"}, "chart axis")
        axis_ids.append(_string(axis["axis_id"], "axis_id"))
        if axis["orientation"] not in ("x", "y", "other"):
            raise ValueError("chart axis orientation is invalid")
        _string(axis["label"], "axis label")
        if axis["scale"] not in ("linear", "log", "time", "category", "unknown"):
            raise ValueError("chart axis scale is invalid")
        if "unit" in axis:
            _string(axis["unit"], "axis unit")
    if len(axis_ids) != len(set(axis_ids)):
        raise ValueError("chart axis IDs must be unique")
    series = payload["series"]
    if not isinstance(series, list) or not series:
        raise ValueError("chart series must be a non-empty array")
    series_ids: list[str] = []
    series_with_data: set[str] = set()
    for item in series:
        item = _object(item, "chart series")
        _required_keys(item, {"series_id", "name"}, {"series_id", "name", "unit", "points", "ranges"}, "chart series")
        series_id = _string(item["series_id"], "series_id")
        series_ids.append(series_id)
        _string(item["name"], "series name")
        if "unit" in item:
            _string(item["unit"], "series unit")
        points = item.get("points", [])
        ranges = item.get("ranges", [])
        if not isinstance(points, list) or not isinstance(ranges, list):
            raise ValueError("chart points and ranges must be arrays")
        for point in points:
            point = _object(point, "chart point")
            _required_keys(point, {"x", "y"}, {"x", "y", "printed"}, "chart point")
            _scalar(point["x"], "point x")
            _scalar(point["y"], "point y")
            if "printed" in point and not isinstance(point["printed"], bool):
                raise ValueError("point printed must be boolean")
        for interval in ranges:
            interval = _object(interval, "chart range")
            _exact_keys(interval, {"axis_id", "lower", "upper", "reason"}, "chart range")
            if interval["axis_id"] not in axis_ids:
                raise ValueError("chart range axis binding is invalid")
            lower = _scalar(interval["lower"], "range lower")
            upper = _scalar(interval["upper"], "range upper")
            if isinstance(lower, (int, float)) and not isinstance(lower, bool) and isinstance(upper, (int, float)) and not isinstance(upper, bool) and lower > upper:
                raise ValueError("chart range lower exceeds upper")
            _string(interval["reason"], "range reason")
        if points or ranges:
            series_with_data.add(series_id)
    if len(series_ids) != len(set(series_ids)):
        raise ValueError("chart series IDs must be unique")
    legend = payload.get("legend", [])
    if not isinstance(legend, list):
        raise ValueError("chart legend must be an array")
    for entry in legend:
        entry = _object(entry, "legend entry")
        _required_keys(entry, {"label"}, {"label", "series_id"}, "legend entry")
        _string(entry["label"], "legend label")
        if "series_id" in entry and entry["series_id"] not in series_ids:
            raise ValueError("legend series binding is invalid")
    printed_values = payload.get("printed_values", [])
    if not isinstance(printed_values, list):
        raise ValueError("printed values must be an array")
    for printed in printed_values:
        printed = _object(printed, "printed value")
        _required_keys(printed, {"label", "value"}, {"label", "value", "unit"}, "printed value")
        _string(printed["label"], "printed value label")
        _scalar(printed["value"], "printed value")
        if "unit" in printed:
            _string(printed["unit"], "printed value unit")
    targets = payload.get("digitization_targets", [])
    if not isinstance(targets, list):
        raise ValueError("digitization targets must be an array")
    targeted_series: set[str] = set()
    for target in targets:
        target = _object(target, "digitization target")
        _exact_keys(target, {"series_id", "axis_ids", "reason"}, "digitization target")
        if target["series_id"] not in series_ids:
            raise ValueError("digitization target series binding is invalid")
        targeted_series.add(target["series_id"])
        target_axes = target["axis_ids"]
        if not isinstance(target_axes, list) or not target_axes or len(target_axes) != len(set(target_axes)) or any(axis_id not in axis_ids for axis_id in target_axes):
            raise ValueError("digitization target axes are invalid")
        _string(target["reason"], "digitization target reason")
    if set(series_ids) - series_with_data - targeted_series:
        raise ValueError("series without supportable data requires a digitization target")
    _validate_observations(payload)


def _validate_diagram(payload: dict[str, Any]) -> None:
    allowed = {"kind", "subtype", "representation_mode", "description", "nodes", "edges", "redactions", "uncertainties"}
    required = {"kind", "subtype", "representation_mode", "description"}
    _required_keys(payload, required, allowed, "diagram payload")
    if payload["subtype"] not in ("hierarchy", "flow", "map", "other"):
        raise ValueError("diagram subtype is invalid")
    if payload["representation_mode"] not in ("structured", "visual_fallback"):
        raise ValueError("diagram representation mode is invalid")
    _string(payload["description"], "diagram description")
    if payload["representation_mode"] == "visual_fallback":
        if "nodes" in payload or "edges" in payload:
            raise ValueError("visual fallback forbids nodes and edges")
    else:
        if "nodes" not in payload or "edges" not in payload:
            raise ValueError("structured diagram requires nodes and edges")
        nodes = payload["nodes"]
        edges = payload["edges"]
        if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
            raise ValueError("structured diagram nodes and edges are invalid")
        node_ids: list[str] = []
        for node in nodes:
            node = _object(node, "diagram node")
            _required_keys(node, {"node_id", "label"}, {"node_id", "label", "node_type"}, "diagram node")
            node_ids.append(_string(node["node_id"], "node_id"))
            _string(node["label"], "node label")
            if "node_type" in node:
                _string(node["node_type"], "node type")
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("diagram node IDs must be unique")
        for edge in edges:
            edge = _object(edge, "diagram edge")
            _required_keys(edge, {"source", "target"}, {"source", "target", "label", "edge_type"}, "diagram edge")
            if edge["source"] not in node_ids or edge["target"] not in node_ids:
                raise ValueError("diagram edge endpoint is invalid")
            for key in ("label", "edge_type"):
                if key in edge:
                    _string(edge[key], f"edge {key}")
    _validate_observations(payload)


def _validate_visual(payload: dict[str, Any]) -> None:
    allowed = {"kind", "subtype", "crop_intent", "alt_text", "long_description", "visible_labels", "redactions", "uncertainties"}
    required = {"kind", "subtype", "crop_intent", "alt_text", "long_description"}
    _required_keys(payload, required, allowed, "visual payload")
    if payload["subtype"] not in ("photo", "map", "illustration", "other"):
        raise ValueError("visual subtype is invalid")
    for key in ("crop_intent", "alt_text", "long_description"):
        _string(payload[key], key)
    labels = payload.get("visible_labels", [])
    if not isinstance(labels, list):
        raise ValueError("visible labels must be an array")
    for label in labels:
        _string(label, "visible label")
    _validate_observations(payload)


def _validate_payload(payload: Any, kind: str) -> dict[str, Any]:
    value = _object(payload, "payload")
    if value.get("kind") != kind:
        raise ValueError("payload kind does not match assignment")
    validators = {"text": _validate_text, "table": _validate_table, "chart": _validate_chart, "diagram": _validate_diagram, "visual": _validate_visual}
    validators[kind](value)
    return _json_copy(value)


def validate_worker_result(
    result: dict[str, Any],
    assignment: dict[str, Any],
    region_anchor: FrozenRegion,
) -> dict[str, Any]:
    assignment = _validate_specialist_assignment(assignment, region_anchor)
    result = _object(result, "specialist worker result")
    _exact_keys(result, {"schema", "assignment_id", "payload"}, "specialist worker result")
    if result["schema"] != "specialist-result-v2":
        raise ValueError("specialist result schema mismatch")
    if result["assignment_id"] != assignment["assignment_id"]:
        raise ValueError("specialist result assignment mismatch")
    return {"schema": "specialist-result-v2", "assignment_id": assignment["assignment_id"], "payload": _validate_payload(result["payload"], assignment["kind"])}
