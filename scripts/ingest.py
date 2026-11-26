#!/usr/bin/env python3
"""Ingest authoritative manifest metadata and source-scoped JATS paragraphs."""
from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Tuple

from common import (
    PipelineError, checkpoint, failure_result, log_issue,
    parse_output_contract, read_json, read_text, save_context, sha256_file,
    source_order, update_run_state, write_json,
)

REQUIRED_INPUTS = [
    "case.json", "task.md", "corpus-manifest.json", "material.json",
    "primary-material.json", "secondary-material.json", "secondary-publisher.xml",
]
BIBLIOGRAPHIC_KEYS = {"doi", "title", "authors", "hash", "license"}


def manifest_sources(document: Any) -> List[Dict[str, Any]]:
    if isinstance(document, list):
        values = document
    elif isinstance(document, dict):
        values = document.get("sources", document.get("papers", document.get("items")))
        if values is None:
            # A mapping keyed by source_id is also accepted.
            values = []
            for key, value in document.items():
                if isinstance(value, dict) and key not in ("metadata", "manifest_version"):
                    item = dict(value)
                    item.setdefault("source_id", key)
                    values.append(item)
    else:
        values = None
    if not isinstance(values, list) or not values:
        raise PipelineError("corpus-manifest.json must contain a non-empty sources list")
    result = []
    seen = set()
    for index, value in enumerate(values):
        if not isinstance(value, dict):
            raise PipelineError("Manifest source %d is not an object" % index)
        item = dict(value)
        source_id = item.get("source_id", item.get("id"))
        if not isinstance(source_id, str) or not source_id.strip():
            raise PipelineError("Manifest source %d has no source_id" % index)
        source_id = source_id.strip()
        if source_id in seen:
            raise PipelineError("Duplicate source_id in manifest: %s" % source_id)
        seen.add(source_id)
        item["source_id"] = source_id
        item["doi"] = item.get("doi") or None
        if item["doi"] is None:
            item["doi_status"] = "not_provided"
        item["title"] = item.get("title") if isinstance(item.get("title"), str) else None
        authors = item.get("authors")
        if isinstance(authors, str):
            authors = [authors]
        item["authors"] = authors if isinstance(authors, list) else ([] if authors is None else None)
        item["hash"] = item.get("hash") or None
        item["license"] = item.get("license") or None
        result.append(item)
    return result


def json_paragraphs(document: Dict[str, Any], default_source_id: str, label: str) -> List[Dict[str, Any]]:
    """Collect paragraph objects from common nested JATS-derived JSON layouts."""
    result: List[Dict[str, Any]] = []

    def walk(node: Any, inherited_source: str, inherited_section: Any = None) -> None:
        if isinstance(node, list):
            for value in node:
                walk(value, inherited_source, inherited_section)
            return
        if not isinstance(node, dict):
            return
        source_id = node.get("source_id", inherited_source)
        section = node.get("section", node.get("section_title", node.get("title", inherited_section)))
        paragraph_id = node.get("paragraph_id", node.get("jats_paragraph_id"))
        text = node.get("text", node.get("paragraph_text"))
        if paragraph_id is None and isinstance(text, str):
            paragraph_id = node.get("id")
        if paragraph_id is not None or isinstance(text, str):
            if not isinstance(source_id, str) or not source_id or not isinstance(paragraph_id, str) or not paragraph_id:
                raise PipelineError("%s contains a paragraph without source_id or JATS paragraph_id" % label)
            if not isinstance(text, str) or not text.strip():
                raise PipelineError("%s paragraph %s has no text" % (label, paragraph_id))
            result.append({"source_id": source_id, "paragraph_id": paragraph_id,
                           "section": section if isinstance(section, str) else None, "text": text.strip()})
            return
        for key, value in node.items():
            if key not in BIBLIOGRAPHIC_KEYS:
                walk(value, source_id, section)

    walk(document, document.get("source_id", default_source_id))
    unique: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in result:
        key = (item["source_id"], item["paragraph_id"])
        if key in unique and unique[key]["text"] != item["text"]:
            raise PipelineError("Conflicting text for %s / %s in %s" % (key[0], key[1], label))
        unique[key] = item
    return list(unique.values())


def jats_paragraphs(path: Path, default_source_id: str) -> List[Dict[str, Any]]:
    try:
        root = ET.fromstring(read_text(path))
    except ET.ParseError as exc:
        raise PipelineError("Invalid JATS XML in %s: %s" % (path, exc))
    declared = root.attrib.get("source_id", root.attrib.get("data-source-id", default_source_id))
    result = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "p":
            continue
        paragraph_id = element.attrib.get("id")
        if not paragraph_id:
            raise PipelineError("JATS paragraph without id in %s" % path)
        text = "".join(element.itertext()).strip()
        if not text:
            raise PipelineError("Empty JATS paragraph %s in %s" % (paragraph_id, path))
        result.append({"source_id": declared, "paragraph_id": paragraph_id, "text": text})
    return result


def root_metadata(document: Dict[str, Any], source_id: str, work: Path, label: str) -> Dict[str, Any]:
    ignored = sorted(BIBLIOGRAPHIC_KEYS.intersection(document.keys()))
    if ignored:
        log_issue(
            work, "non_authoritative_metadata_ignored",
            "%s root bibliographic fields were ignored; the manifest is authoritative for %s" % (label, source_id),
            "warning", "ingest", {"source_id": source_id, "fields": ignored},
        )
    excluded = BIBLIOGRAPHIC_KEYS.union({"paragraphs", "body", "content", "source_id"})
    metadata = {key: value for key, value in document.items() if key not in excluded}
    metadata["metadata_scope"] = "only_%s" % source_id
    return metadata


def merge_representations(work: Path, source_id: str, material: List[Dict[str, Any]],
                          publisher: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in material + publisher:
        if item["source_id"] != source_id:
            raise PipelineError("Paragraph source mismatch: expected %s, got %s" % (
                source_id, item["source_id"]))
        old = by_id.get(item["paragraph_id"])
        if old and old["text"] != item["text"]:
            raise PipelineError("Conflicting text for %s / %s across material representations" % (
                source_id, item["paragraph_id"]))
        by_id[item["paragraph_id"]] = item
    return [by_id[key] for key in sorted(by_id)]


def select_source_id(role: str, document: Dict[str, Any], manifest: List[Dict[str, Any]],
                     used: set, work: Path) -> str:
    root_id = document.get("source_id")
    manifest_ids = {item["source_id"] for item in manifest}
    if root_id in manifest_ids and root_id not in used:
        return root_id
    filename = role + "-material.json"
    for item in manifest:
        values = [item.get(key) for key in ("role", "material_role", "file", "path", "material_file")]
        if item["source_id"] in used:
            continue
        if role in values or any(isinstance(value, str) and value.endswith(filename) for value in values):
            return item["source_id"]
    for item in manifest:
        if item["source_id"] not in used:
            log_issue(work, "source_order_fallback",
                      "%s source was selected by deterministic manifest order because no explicit binding was present" % role,
                      "warning", "ingest", {"source_id": item["source_id"]})
            return item["source_id"]
    raise PipelineError("No distinct manifest source is available for %s" % role)


def run(input_dir: Path, resources: Path, work: Path, output: Path) -> Dict[str, Any]:
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    save_context(work, output_dir=str(output), input_dir=str(input_dir))
    missing = [name for name in REQUIRED_INPUTS if not (input_dir / name).is_file()]
    degraded = ["Missing input file: %s" % name for name in missing]
    for name in missing:
        log_issue(work, "input_missing", "Input file is missing: %s" % name, "error", "ingest")
    for required in ("case.json", "corpus-manifest.json"):
        if required in missing:
            raise PipelineError("Core input is unavailable: %s" % required)
    if not resources.is_file():
        degraded.append("Resources declaration is missing: %s" % resources)
        log_issue(work, "resources_missing", "Resources file is missing; using the standard-library fallback: %s" % resources,
                  "warning", "ingest")

    case = read_json(input_dir / "case.json")
    if not isinstance(case, dict) or not isinstance(case.get("case_id"), str) or not case["case_id"]:
        raise PipelineError("case.json must contain a non-empty case_id")
    manifest_document = read_json(input_dir / "corpus-manifest.json")
    manifest = manifest_sources(manifest_document)
    manifest_by_id = {item["source_id"]: item for item in manifest}
    material_index = read_json(input_dir / "material.json") if "material.json" not in missing else {}
    primary = read_json(input_dir / "primary-material.json") if "primary-material.json" not in missing else {}
    secondary = read_json(input_dir / "secondary-material.json") if "secondary-material.json" not in missing else {}
    if not isinstance(material_index, dict) or not isinstance(primary, dict) or not isinstance(secondary, dict):
        raise PipelineError("material JSON files must be objects")
    if len(manifest) < 2:
        raise PipelineError("The two-paper pipeline requires at least two manifest sources")
    first_id = select_source_id("primary", primary, manifest, set(), work)
    second_id = select_source_id("secondary", secondary, manifest, {first_id}, work)
    if primary.get("source_id", first_id) != first_id or secondary.get("source_id", second_id) != second_id:
        raise PipelineError("Per-paper source_id values conflict with the manifest bindings")

    # material.json is the primary paragraph index; per-paper files are fallbacks.
    material_paragraphs: Dict[str, List[Dict[str, Any]]] = {}
    if material_index:
        for item in json_paragraphs(material_index, "", "material.json"):
            material_paragraphs.setdefault(item["source_id"], []).append(item)
    primary_paragraphs = material_paragraphs.get(first_id) or json_paragraphs(primary, first_id, "primary-material.json")
    secondary_json = material_paragraphs.get(second_id) or json_paragraphs(secondary, second_id, "secondary-material.json")
    publisher = []
    publisher_path = input_dir / "secondary-publisher.xml"
    if publisher_path.is_file():
        try:
            publisher = jats_paragraphs(publisher_path, second_id)
        except PipelineError as exc:
            degraded.append(str(exc))
            log_issue(work, "publisher_xml_unusable", str(exc), "error", "ingest")
    if not primary_paragraphs and not secondary_json and not publisher:
        raise PipelineError("No processable paper paragraphs remain after ingest fallbacks")
    # Publisher XML is a formula/subscript check, not a replacement for material.json.
    paragraphs_by_source = {
        first_id: merge_representations(work, first_id, primary_paragraphs, []),
        second_id: merge_representations(work, second_id, secondary_json or publisher, []),
    }
    for sid, paragraphs in paragraphs_by_source.items():
        if not paragraphs:
            message = "No source-scoped paragraphs available for %s; retaining other sources as partial" % sid
            degraded.append(message)
            log_issue(work, "source_without_paragraphs", message, "error", "ingest")

    # Additional manifest sources may be described by material.json, but metadata
    # is never copied from primary or secondary roots to another source.
    extra_paragraphs: Dict[str, List[Dict[str, Any]]] = material_paragraphs

    sources = []
    for item in manifest:
        sid = item["source_id"]
        if sid == first_id:
            scoped_metadata = root_metadata(primary, sid, work, "primary-material.json")
            paragraphs = paragraphs_by_source[sid]
        elif sid == second_id:
            scoped_metadata = root_metadata(secondary, sid, work, "secondary-material.json")
            paragraphs = paragraphs_by_source[sid]
        else:
            scoped_metadata = {"metadata_scope": "only_%s" % sid}
            paragraphs = extra_paragraphs.get(sid, [])
        if not paragraphs:
            continue
        # Only these manifest fields populate authoritative graph provenance.
        authoritative = {
            "source_id": sid, "doi": item["doi"], "doi_status": item.get("doi_status"),
            "title": item["title"], "authors": item["authors"], "hash": item["hash"],
            "hash_scope": item.get("hash_scope"), "license": item["license"],
        }
        source = dict(authoritative)
        source["root_metadata"] = scoped_metadata
        source["paragraphs"] = paragraphs
        sources.append(source)

    task_text = read_text(input_dir / "task.md") if "task.md" not in missing else ""
    contract = parse_output_contract(task_text)
    if not contract:
        degraded.append("No parseable output_contract was supplied; only the base result fields are guaranteed")
    corpus = {
        "case_id": case["case_id"],
        "synthetic": bool(case.get("synthetic", False)),
        "case": case,
        "sources": sources,
        "output_contract": contract,
        "material_index": material_index,
    }
    provenance = {
        "case_id": case["case_id"],
        "metadata_authority": "corpus-manifest.json",
        "location_scheme": "JATS paragraph_id",
        "primary_root_scope": first_id,
        "secondary_root_scope": second_id,
        "inputs": {name: sha256_file(input_dir / name) for name in REQUIRED_INPUTS if (input_dir / name).is_file()},
        "missing_inputs": missing,
        "resources": ({"filename": resources.name, "hash": sha256_file(resources)}
                      if resources.is_file() else {"filename": resources.name, "status": "missing"}),
        "sources": [{key: value for key, value in source.items() if key != "paragraphs"} for source in sources],
        "papers": [{key: source.get(key) for key in
                    ("source_id", "doi", "title", "authors", "hash", "license")}
                   for source in sources],
    }
    write_json(work / "corpus.json", corpus)
    write_json(work / "task.json", {"case_id": case["case_id"], "output_contract": contract})
    write_json(work / "provenance.json", provenance)
    write_json(output / "provenance.json", provenance)
    write_json(work / "run_state.json", {"status": "partial" if degraded else "ingested",
                                         "partial_reasons": sorted(set(degraded)), "dropped_batches": []})
    checkpoint(work, "ingest", "partial" if degraded else "complete", case_id=case["case_id"],
               source_count=len(sources), paragraph_count=sum(len(source["paragraphs"]) for source in sources))
    return corpus


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        corpus = run(args.input, args.resources, args.work, args.output)
        print(json.dumps({"status": "partial" if read_json(args.work / "run_state.json")["status"] == "partial" else "complete",
                          "case_id": corpus["case_id"], "sources": len(corpus["sources"])}, ensure_ascii=False))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        failure_result(args.work, args.output, "ingest", str(exc))
        print(json.dumps({"status": "refused", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
