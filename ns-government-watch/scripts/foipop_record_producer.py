#!/usr/bin/env python3
"""Produce a compact candidate + private independently grounded approvals.

Frozen census and frame hashes are mandatory. No canonical database, inference,
cloud, or public writes. All output is local and outside the repository.
"""
from __future__ import annotations

import argparse
from collections import Counter
import copy
import hashlib
import json
import os
from pathlib import Path
import re

import foipop_record_artifact as artifact
from foipop_conversion_census import Census, SourceDrift, encoded
import foipop_runtime_paths as runtime_paths
from foipop_seal_issuer import (APPROVAL_SCHEMA, DATASET_INPUT_SCHEMA, DATASET_SUBMISSION_SCHEMA,
    REISSUE, DatasetAdmitter, SealIssuer, approval_for, bind_dataset, dataset_registry, record_lookup_for,
    transient_reasons)


def write_json(path, value):
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
    data = encoded(value) + b"\n"
    with path.open("xb") as f:
        os.chmod(path, 0o600)
        f.write(data)
    return hashlib.sha256(data).hexdigest()


def _attached_datasets(datasets_dir, rid, output):
    """Copy the producer's admitted datasets for one record beside its root (bytes unchanged).

    ``datasets_dir`` is a ``produce_datasets`` output; only its ``datasets/<record_id>/``
    files (the admitted ones) are attached. This is still a proposal: the compact
    projection projects a dataset only when the independent WP4 registry admits it.
    """
    source = Path(datasets_dir) / "datasets" / rid
    attached = []
    for path in sorted(source.glob("*.json")) if source.is_dir() else []:
        relative = f"records/{rid}/datasets/{path.name}"
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = path.read_bytes()
        with target.open("xb") as f:
            os.chmod(target, 0o600)
            f.write(data)
        attached.append(dict(path=relative, sha256=hashlib.sha256(data).hexdigest()))
    return attached


def _prior_production(reuse):
    """This producer's own prior output: entries by record ID (hash-checked on read)."""
    if reuse is None:
        return None, {}
    reuse = Path(reuse).expanduser().resolve()
    batch = json.loads((reuse / "compact-input.json").read_bytes())
    if batch.get("schema") != "foipop.compact-input/v1":
        raise ValueError("unsupported reused compact input")
    receipt = json.loads((reuse / "private/producer-receipt.json").read_bytes())
    selections = {r["record_id"]: r.get("selection_sha256") for r in receipt["records"]}
    return reuse, {e["record_id"]: dict(e, _selection_sha256=selections.get(e["record_id"])) for e in batch["records"]}


def _carry(issuer, reuse, entry):
    """Reuse a prior record only if ``SealIssuer.carried`` accepts its sealed root."""
    def read(relative, sha256=None):
        path = (reuse / relative).resolve()
        if not path.is_relative_to(reuse):
            raise ValueError("reused path escapes its directory")
        data = path.read_bytes()
        if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError("reused file digest mismatch")
        return json.loads(data)
    try:
        if not entry.get("_selection_sha256"):
            return None  # no hash-pinned selection record (older producer output): re-select
        selection = read(f"private/{entry['record_id']}/selection.json", entry["_selection_sha256"])
        if transient_reasons(selection):
            return None  # degraded by the environment (disk, budget, tool, unreadable file): retry
        root = read(entry["root_path"], entry["root_sha256"])
        if root["record_id"] != entry["record_id"] or not issuer.carried(root, entry["metadata"]):
            return None
        return dict(root=root, provenance=read(entry["provenance_path"], entry["provenance_sha256"]),
                    seal_context=read(entry["seal_context_path"], entry["seal_context_sha256"]),
                    metadata=entry["metadata"], selection=selection)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def produce(census_path, census_sha256, frame_path, frame_sha256, output, *, page_sidecar=None, page_sidecar_sha256=None,
            datasets_dir=None, reuse=None):
    """``reuse``: this producer's prior output directory (successor batches). Records whose
    inputs are unchanged keep their prior sealed bytes instead of being re-selected."""
    output = Path(output).expanduser().resolve()
    if any(output.is_relative_to(root) for root in runtime_paths.protected_checkouts()):
        raise ValueError("producer output must be outside the repository")
    frame_bytes = Path(frame_path).read_bytes()
    if hashlib.sha256(frame_bytes).hexdigest() != frame_sha256:
        raise SourceDrift("record frame hash drift")
    frame = json.loads(frame_bytes)
    if (not isinstance(frame, list) or not frame or any(not isinstance(r, str) for r in frame)
        or len(frame) != len(set(frame))):
        raise ValueError("record frame must be a nonempty unique list of record IDs")
    reuse, prior = _prior_production(reuse)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    with Census(census_path) as census:
        issuer = SealIssuer(census, census_sha256=census_sha256,
            page_sidecar=page_sidecar, page_sidecar_sha256=page_sidecar_sha256)
        for rid in frame:
            issuer.record(rid)  # Frame identity errors are not candidate failures.
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", rid):
                raise ValueError("record ID cannot use compact routes")
        generation = artifact._digest(dict(census_sha256=census_sha256, frame_sha256=frame_sha256,
                                           record_ids=frame, selector=issuer.build_inputs))
        entries, approvals, stats = [], [], []
        carried_count = 0
        for rid in frame:
            selection = None
            failure = None
            carried = _carry(issuer, reuse, prior[rid]) if rid in prior else None
            if carried is not None:
                carried_count += 1
                context, failure = carried["seal_context"], carried["selection"]["record_rejection"]
                selection = dict(root=carried["root"], provenance=carried["provenance"], metadata=carried["metadata"],
                                 assessments=carried["selection"]["assessments"],
                                 rejections=carried["selection"]["rejections"])
            else:
                try:
                    selection = issuer.plan(rid)
                    context = issuer.issue(selection["root"], selection["provenance"], selection["metadata"])
                except (ValueError, KeyError, TypeError) as exc:
                    # Reject, retain privately, then derive a NEW inventory-only
                    # shell. Never rehash the failed candidate as an approval.
                    failure = dict(error_type=type(exc).__name__, reason=str(exc), rejected_candidate=selection)
                    selection = issuer.plan(rid, shell=True)
                    context = issuer.issue(selection["root"], selection["provenance"], selection["metadata"], shell=True)
            root, provenance, metadata = (selection[k] for k in ("root", "provenance", "metadata"))
            entry = dict(record_id=rid, metadata=metadata, assets=[])
            if datasets_dir is not None:
                attached = _attached_datasets(datasets_dir, rid, output)
                if attached:
                    entry["datasets"] = attached
            for field, value, relative in (
                ("root", root, f"records/{rid}/root.json"),
                ("provenance", provenance, f"records/{rid}/provenance.json"),
                ("seal_context", context, f"private/{rid}/seal-context.json"),
            ):
                entry[field + "_path"] = relative
                entry[field + "_sha256"] = write_json(output / relative, value)
            selection_doc = dict(assessments=selection["assessments"], rejections=selection["rejections"],
                                 record_rejection=failure)
            selection_sha = write_json(output / f"private/{rid}/selection.json", selection_doc)
            entries.append(entry)
            approvals.append(approval_for(root, metadata, provenance, context))
            kinds = Counter(b["kind"] for b in root["blocks"])
            stat = dict(record_id=rid, blocks=len(root["blocks"]), tables=kinds["table"], charts=kinds["chart"],
                diagrams=kinds["diagram"], paragraphs=kinds["paragraph"], redactions=kinds["redaction"],
                selected_note_spans=sum(e["tool"]["name"] == "census-note-span-selector" for e in provenance["evidence"]),
                typed_residuals=sum(r["reason"] == "typed_structure_requires_localized_selection" for r in selection["rejections"]),
                residuals=len(root["residuals"]),
                shell=not any(kinds[k] for k in ("paragraph", "table", "chart", "diagram", "image")),
                source_count=len(selection["assessments"]),
                selected_sources=sum(a["disposition"] == "selected_with_residuals" for a in selection["assessments"]),
                rejections=len(selection["rejections"]) + int(failure is not None),
                warnings=root["quality"]["public_warning"],
                redaction_presence="present" if artifact.has_redactions(root) or artifact.has_redactions(provenance) else "unknown",
                carried=carried is not None, selection_sha256=selection_sha,
                transient_reasons=transient_reasons(selection_doc))
            stats.append(stat)
            print(json.dumps({k: v for k, v in stat.items() if k != "warnings"}), flush=True)
        registry = dict(schema=APPROVAL_SCHEMA, input_generation_sha256=generation, records=approvals)
        registry_path = output / "private/seal-approvals.json"
        registry_sha = write_json(registry_path, registry)
        manifest_path = output / "compact-input.json"
        manifest_sha = write_json(manifest_path, dict(schema="foipop.compact-input/v1", input_generation_sha256=generation,
            expected_record_ids=frame, records=entries))
        receipt = dict(status="issued", census_sha256=census_sha256, frame_sha256=frame_sha256,
            input_generation_sha256=generation, manifest_path=str(manifest_path), manifest_sha256=manifest_sha,
            carried_records=carried_count,
            seal_approval_registry=str(registry_path), seal_approval_sha256=registry_sha, records=stats)
        write_json(output / "private/producer-receipt.json", receipt)
        return receipt


def _dataset_item(item, lookup):
    """Producer view of one WP3 selection: candidate + receipt + selected dataset, links bound.

    Everything here is a proposal. The URLs come from the producer's own record lookup;
    the issuer derives them again and re-runs the selector before anything is admitted.
    """
    load = lambda key: json.loads(Path(item[key]).read_bytes())
    candidate, receipt, selected = load("candidate_path"), load("receipt_path"), load("dataset_path")
    record = lookup(item["record_id"])
    try:
        offered = bind_dataset(selected, record)
    except (ValueError, KeyError, TypeError):
        offered = selected  # Unbindable (e.g. null official links): offer as is; the issuer rejects.
    return dict(schema=DATASET_SUBMISSION_SCHEMA, record_id=item["record_id"], anchor=item["anchor"],
                candidate=candidate, receipt=receipt, dataset=offered)


class _AdmitOnce:
    """The producer's own admission, memoised per exact submission (one selector run each)."""

    def __init__(self, admitter):
        self.admitter, self.record_source, self._seen = admitter, admitter.record_source, {}

    def admit(self, submission):
        key = hashlib.sha256(artifact.canonical_json(submission).encode()).hexdigest()
        if key not in self._seen:
            try:
                self._seen[key] = (self.admitter.admit(submission), None)
            except ValueError as exc:
                self._seen[key] = (None, exc)
        result, error = self._seen[key]
        if error is not None:
            raise error
        return copy.deepcopy(result)


def produce_datasets(dataset_frame, output, *, census_path=None, census_sha256=None, canonical_uri=None,
                     pdf_dir=None, reissue=True, jobs=8):
    """Dataset submissions + the producer's own admission registry (all local, private).

    ``dataset_frame`` lists ``{record_id, anchor, candidate_path, receipt_path, dataset_path}``
    (the WP2->WP3 lane outputs). When the producer's own admission says a receipt must be
    reissued (selector code/tools or raster/mask revision changed), it re-runs the selector
    on the same frozen candidate and offers the fresh receipt; the issuer still re-runs it.
    Only admitted datasets are written under ``datasets/``; rejections stay private.
    """
    output = Path(output).expanduser().resolve()
    if any(output.is_relative_to(root) for root in runtime_paths.protected_checkouts()):
        raise ValueError("producer output must be outside the repository")
    items = json.loads(Path(dataset_frame).read_bytes())
    if not isinstance(items, list) or not items:
        raise ValueError("dataset frame must be a nonempty list")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)

    def run(lookup, source):
        admitter = DatasetAdmitter(lookup, record_source=source, workdir=output / "work", jobs=jobs)
        cache = _AdmitOnce(admitter)
        entries, submissions, stats = [], [], []
        for item in items:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", item["record_id"]):
                raise ValueError("record ID cannot use compact routes")
            submission = _dataset_item(item, lookup)
            reissued = False
            if reissue:
                try:
                    cache.admit(submission)
                except ValueError as exc:
                    if str(exc).endswith(REISSUE):
                        rid = item["record_id"]
                        pdf = lookup(rid)["pdf"]
                        selected, receipt = admitter.selector.select(
                            submission["candidate"], lambda sha: Path(pdf["path"]), output / "work",
                            versions=admitter.versions, jobs=jobs)
                        submission.update(receipt=receipt, dataset=bind_dataset(selected, lookup(rid)))
                        reissued = True
            dataset_id = submission["candidate"].get("dataset_id")
            relative = f"private/datasets/{item['record_id']}/{dataset_id}.submission.json"
            sha = write_json(output / relative, submission)
            entries.append(dict(record_id=item["record_id"], anchor=item["anchor"], dataset_id=dataset_id,
                                submission_path=relative, submission_sha256=sha))
            submissions.append(submission)
            stats.append(dict(record_id=item["record_id"], anchor=item["anchor"], dataset_id=dataset_id,
                              reissued=reissued))

        def note(entry, admitted, result):
            stat = next(s for s in stats if s["dataset_id"] == entry["dataset_id"])
            if admitted is None:
                stat.update(status="rejected", reason=result["reason"])
                return
            stat.update(status="admitted", coverage=admitted["coverage"],
                        dataset_sha256=result["dataset_sha256"])
            write_json(output / f"datasets/{entry['record_id']}/{entry['dataset_id']}.json", admitted)
        registry = dataset_registry(cache, entries, submissions, on_result=note)
        registry_sha = write_json(output / "private/dataset-admissions.json", registry)
        manifest_sha = write_json(output / "dataset-input.json", dict(schema=DATASET_INPUT_SCHEMA,
            record_source=source, input_generation_sha256=registry["input_generation_sha256"], entries=entries))
        receipt = dict(status="issued", record_source=source, manifest_path=str(output / "dataset-input.json"),
            manifest_sha256=manifest_sha, dataset_admission_registry=str(output / "private/dataset-admissions.json"),
            dataset_admission_sha256=registry_sha, admitted=len(registry["admissions"]),
            rejected=len(registry["rejections"]), datasets=stats)
        write_json(output / "private/dataset-producer-receipt.json", receipt)
        return receipt
    try:
        if census_path is not None:
            with Census(census_path) as census:
                return run(*record_lookup_for(census=census, census_sha256=census_sha256))
        return run(*record_lookup_for(canonical_uri=canonical_uri, pdf_dir=pdf_dir))
    finally:
        work = output / "work"
        if work.exists():
            import shutil
            shutil.rmtree(work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--census", type=Path)
    parser.add_argument("--census-sha256")
    parser.add_argument("--frame", type=Path)
    parser.add_argument("--frame-sha256")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--page-sidecar", type=Path)
    parser.add_argument("--page-sidecar-sha256")
    parser.add_argument("--dataset-frame", type=Path, help="WP3 selections to submit (dataset mode)")
    parser.add_argument("--canonical-ro", help="read-only canonical file: URI (dataset mode without a census)")
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--no-reissue", action="store_true")
    parser.add_argument("--attach-datasets", type=Path,
                        help="a --dataset-frame output: list its admitted datasets on each record's compact input")
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--reuse-produced", type=Path, help="this producer's prior output (successor batches)")
    args = parser.parse_args()
    if args.dataset_frame:
        receipt = produce_datasets(args.dataset_frame, args.output, census_path=args.census,
            census_sha256=args.census_sha256, canonical_uri=args.canonical_ro, pdf_dir=args.pdf_dir,
            reissue=not args.no_reissue, jobs=args.jobs)
        print(json.dumps({k: v for k, v in receipt.items() if k != "datasets"}, indent=2))
        return
    if not all((args.census, args.census_sha256, args.frame, args.frame_sha256)):
        parser.error("record production needs --census, --census-sha256, --frame, --frame-sha256")
    receipt = produce(args.census, args.census_sha256, args.frame, args.frame_sha256, args.output,
        page_sidecar=args.page_sidecar, page_sidecar_sha256=args.page_sidecar_sha256, datasets_dir=args.attach_datasets,
        reuse=args.reuse_produced)
    print(json.dumps({k: v for k, v in receipt.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()
