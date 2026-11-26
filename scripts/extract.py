#!/usr/bin/env python3
"""Prepare, validate, or heuristically degrade six-type entity extraction."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from common import (
    ATTRIBUTIONS, ENTITY_TYPES, EVIDENCE_STRENGTHS, PipelineError, checkpoint,
    clean_generated_files, compact_aliases, evidence_item, extract_records,
    failure_result, log_issue, make_batches, model_calls, normalize_space,
    normalize_term, paragraph_map, read_json, record_model_call, save_context,
    sentence_spans, source_order, update_run_state, write_json,
)

RESPONSE_CONTRACT = {
    "entities": [{
        "surface": "verbatim mention, also a substring of quote",
        "canonical_name": "surface or a conservative alias-expanded name",
        "entity_type": "one of researcher/material/method/task/metric/conclusion",
        "aliases": ["optional verbatim aliases"],
        "source_id": "source_id supplied in this batch",
        "paragraph_id": "JATS paragraph_id supplied in this batch",
        "quote": "exact substring of the designated paragraph",
        "attribution": "author_claim/cited_claim/unknown",
        "evidence_strength": "direct/qualified/reported",
        "identifiers": {"optional_strong_identifier": "optional value"},
    }]
}


def corpus_paragraphs(corpus: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {"source_id": source["source_id"], "paragraph_id": paragraph["paragraph_id"],
         "text": paragraph["text"]}
        for source in corpus.get("sources", []) for paragraph in source.get("paragraphs", [])
    ]


def prepare(work: Path) -> List[Dict[str, Any]]:
    corpus = read_json(work / "corpus.json")
    batches = make_batches("entity", corpus_paragraphs(corpus), max_chars=4500, max_batches=20)
    directory = work / "extraction_batches"
    clean_generated_files(directory)
    for batch in batches:
        batch["case_id"] = corpus["case_id"]
        batch["response_contract"] = RESPONSE_CONTRACT
        write_json(directory / (batch["batch_id"] + ".json"), batch)
    clean_generated_files(work / "extraction_retry_requests")
    write_json(work / "extraction_state.json", {
        "status": "prepared", "mode": None, "batch_count": len(batches),
        "batch_ids": [batch["batch_id"] for batch in batches], "dropped_batches": [],
    })
    checkpoint(work, "extract_prepare", "complete", batch_count=len(batches))
    return batches


def item_keys(batch: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    return {(item["source_id"], item["paragraph_id"]): item["text"] for item in batch.get("items", [])}


def validate_entity(record: Dict[str, Any], batch: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    errors = []
    if "entity_type" not in record and "type" in record:
        record = dict(record)
        record["entity_type"] = record["type"]
    required = ["surface", "canonical_name", "entity_type", "source_id", "paragraph_id", "quote",
                "attribution", "evidence_strength"]
    for key in required:
        if key not in record:
            errors.append("missing %s" % key)
    if errors:
        return {}, errors
    for key in ("surface", "canonical_name", "source_id", "paragraph_id", "quote"):
        if not isinstance(record[key], str) or not record[key]:
            errors.append("%s must be a non-empty string" % key)
    if record["entity_type"] not in ENTITY_TYPES:
        errors.append("invalid entity_type %r" % record["entity_type"])
    if record["attribution"] not in ATTRIBUTIONS:
        errors.append("invalid attribution %r" % record["attribution"])
    if record["evidence_strength"] not in EVIDENCE_STRENGTHS:
        errors.append("invalid evidence_strength %r" % record["evidence_strength"])
    key = (record["source_id"], record["paragraph_id"])
    text = item_keys(batch).get(key)
    if text is None:
        errors.append("source_id+paragraph_id is not in this batch")
    else:
        if record["quote"] not in text:
            errors.append("quote is not an exact substring of the designated paragraph")
        if record["surface"] not in record["quote"]:
            errors.append("surface is not an exact substring of quote")
    aliases = record.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(item, str) and item for item in aliases):
        errors.append("aliases must be a list of non-empty strings")
        aliases = []
    identifiers = record.get("identifiers", {})
    if not isinstance(identifiers, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k and v for k, v in identifiers.items()):
        errors.append("identifiers must be an object of non-empty string pairs")
        identifiers = {}
    if errors:
        return {}, errors
    clean = {
        "surface": record["surface"],
        "canonical_name": normalize_space(record["canonical_name"]),
        "entity_type": record["entity_type"],
        "aliases": compact_aliases(aliases, record["canonical_name"]),
        "source_id": record["source_id"], "paragraph_id": record["paragraph_id"],
        "quote": record["quote"], "attribution": record["attribution"],
        "evidence_strength": record["evidence_strength"], "identifiers": identifiers,
    }
    return clean, []


def assign_entity_ids(entities: List[Dict[str, Any]], corpus: Dict[str, Any]) -> List[Dict[str, Any]]:
    orders = source_order(corpus)
    paragraph_positions = {
        (source["source_id"], p["paragraph_id"]): index
        for source in corpus["sources"] for index, p in enumerate(source["paragraphs"])
    }
    unique: Dict[str, Dict[str, Any]] = {}
    for entity in entities:
        key = json.dumps(entity, ensure_ascii=False, sort_keys=True)
        unique.setdefault(key, entity)
    ordered = sorted(unique.values(), key=lambda item: (
        orders.get(item["source_id"], 9999),
        paragraph_positions.get((item["source_id"], item["paragraph_id"]), 999999),
        item["quote"].find(item["surface"]), item["entity_type"],
        normalize_term(item["canonical_name"]), item["surface"], item["quote"],
    ))
    result = []
    for index, entity in enumerate(ordered, 1):
        item = dict(entity)
        item["entity_id"] = "E%04d" % index
        item["evidence"] = [evidence_item(
            item["source_id"], item["paragraph_id"], item["quote"], surface=item["surface"],
            attribution=item["attribution"], evidence_strength=item["evidence_strength"],
        )]
        result.append(item)
    return result


def retry_request(work: Path, batch: Dict[str, Any], errors: List[str]) -> None:
    write_json(work / "extraction_retry_requests" / (batch["batch_id"] + ".json"), {
        "batch_id": batch["batch_id"], "attempt": 1, "errors": errors,
        "original_batch": batch, "response_contract": RESPONSE_CONTRACT,
        "instruction": "Write one corrected response to extraction_responses_retry/<batch_id>.json; "
                       "only one retry is permitted.",
    })


def validate(work: Path, retry: bool = False) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    batch_paths = sorted((work / "extraction_batches").glob("entity-B*.json"))
    if not batch_paths:
        raise PipelineError("No extraction batches; run extract.py prepare first")
    entities: List[Dict[str, Any]] = []
    batch_reports = []
    retry_needed = []
    dropped = []
    partial_batches = []
    for batch_path in batch_paths:
        batch = read_json(batch_path)
        batch_id = batch["batch_id"]
        primary = work / "extraction_responses" / (batch_id + ".json")
        retry_path = work / "extraction_responses_retry" / (batch_id + ".json")
        response_path = retry_path if retry and retry_path.exists() else primary
        errors: List[str] = []
        records: List[Dict[str, Any]] = []
        if not response_path.exists():
            errors.append("Missing model response: %s" % response_path)
        else:
            try:
                payload = read_json(response_path)
                records = extract_records(payload, "entities")
            except PipelineError as exc:
                errors.append(str(exc))
                records = []
        clean_records = []
        for index, record in enumerate(records):
            clean, record_errors = validate_entity(record, batch)
            if record_errors:
                errors.extend("entity[%d]: %s" % (index, error) for error in record_errors)
            else:
                clean_records.append(clean)
        report = {"batch_id": batch_id, "response": response_path.name,
                  "valid_entities": len(clean_records), "errors": errors}
        batch_reports.append(report)
        entities.extend(clean_records)
        if errors:
            retry_request(work, batch, errors)
            if retry:
                partial_batches.append(batch_id)
                if not clean_records:
                    dropped.append(batch_id)
                log_issue(work, "extraction_records_dropped",
                          "Entity batch %s retained %d valid records and rejected invalid input after its single retry" %
                          (batch_id, len(clean_records)), "error", "extract", errors)
            else:
                retry_needed.append(batch_id)
    dropped = sorted(dropped)
    partial_batches = sorted(partial_batches)
    retry_needed = sorted(retry_needed)
    status = "partial" if dropped or partial_batches else ("retry_required" if retry_needed else "complete")
    state = {
        "status": status, "mode": "model", "batch_count": len(batch_paths),
        "dropped_batches": dropped, "partial_batches": partial_batches, "retry_required": retry_needed,
        "retried": retry, "batches": batch_reports,
    }
    write_json(work / "extraction_validation.json", state)
    write_json(work / "extraction_state.json", state)
    raw = {
        "case_id": corpus["case_id"], "status": status, "extraction_mode": "model",
        "entities": assign_entity_ids(entities, corpus), "dropped_batches": dropped,
    }
    write_json(work / "entities.raw.json", raw)
    reasons = ["Entity extraction rejected invalid records or batches after retry: %s" %
               ", ".join(partial_batches)] if partial_batches else []
    if retry_needed:
        reasons.append("Entity responses require one correction retry: %s" % ", ".join(retry_needed))
    update_run_state(work, status="partial" if status != "complete" else "entities_complete",
                     partial_reasons=reasons)
    checkpoint(work, "extract_validate", status, batch_count=len(batch_paths), dropped=dropped,
               retry_required=retry_needed)
    if retry_needed:
        raise PipelineError("Invalid or missing entity model responses; one retry is available for: %s" %
                            ", ".join(retry_needed))
    return raw


NAME = r"[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*"


def sentence_for(text: str, start: int, end: int) -> str:
    for span_start, span_end, sentence in sentence_spans(text):
        if span_start <= start and end <= span_end:
            return sentence
    return text.strip()


def attribution_for(text: str) -> Tuple[str, str]:
    lower = text.casefold()
    if re.search(r"\b(cited|previous work|reported by|according to)\b", lower):
        return "cited_claim", "reported"
    if re.search(r"\b(may|might|suggest|qualified|uncertain|possibly)\b", lower):
        attribution = "author_claim" if re.search(r"\bwe\b|\bour\b", lower) else "unknown"
        return attribution, "qualified"
    if re.search(r"\bwe\b|\bour\b", lower):
        return "author_claim", "direct"
    return "unknown", "direct"


def heuristic_entities(corpus: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Explicit label/pattern fallback only; no example names are hard-coded."""
    records: List[Dict[str, Any]] = []
    for source in corpus["sources"]:
        for paragraph in source["paragraphs"]:
            text = paragraph["text"]
            for entity_type in ENTITY_TYPES:
                pattern = re.compile(r"\b" + entity_type + r"\s+(" + NAME + r")", flags=re.IGNORECASE)
                for match in pattern.finditer(text):
                    surface = match.group(1)
                    quote = sentence_for(text, match.start(1), match.end(1))
                    tail = text[match.end(1):match.end(1) + 60]
                    aliases: List[str] = []
                    parenthetical = re.match(r"\s*\((" + NAME + r")\)", tail)
                    if parenthetical:
                        aliases.append(parenthetical.group(1))
                    called = re.match(r"\s*(?:,|is)?\s*also called\s+(" + NAME + r")", tail,
                                      flags=re.IGNORECASE)
                    if called:
                        aliases.append(called.group(1))
                    attribution, strength = attribution_for(quote)
                    records.append({
                        "surface": surface, "canonical_name": surface, "entity_type": entity_type,
                        "aliases": compact_aliases(aliases, surface), "source_id": source["source_id"],
                        "paragraph_id": paragraph["paragraph_id"], "quote": quote,
                        "attribution": attribution, "evidence_strength": strength, "identifiers": {},
                    })
    # Enrich names elsewhere in the same source only when an explicit alias phrase
    # occurs in the exact paragraph; no cross-paper alias reuse is performed.
    by_source_name = {(item["source_id"], item["canonical_name"]): item for item in records}
    for source in corpus["sources"]:
        for paragraph in source["paragraphs"]:
            text = paragraph["text"]
            for match in re.finditer(r"\b(" + NAME + r")\s*(?:,|is)?\s*also called\s+(" + NAME + r")",
                                     text, flags=re.IGNORECASE):
                item = by_source_name.get((source["source_id"], match.group(1)))
                if item and item["paragraph_id"] == paragraph["paragraph_id"]:
                    item["aliases"] = compact_aliases(item["aliases"] + [match.group(2)], item["canonical_name"])
    return records


def heuristic(work: Path) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    records = heuristic_entities(corpus)
    raw = {
        "case_id": corpus["case_id"], "status": "partial", "extraction_mode": "heuristic",
        "precision_warning": "Generic explicit-label heuristic; low-precision fallback, not model extraction.",
        "entities": assign_entity_ids(records, corpus), "dropped_batches": [],
    }
    write_json(work / "entities.raw.json", raw)
    state = {"status": "partial", "mode": "heuristic", "batch_count": 0,
             "dropped_batches": [], "entity_count": len(raw["entities"])}
    write_json(work / "extraction_state.json", state)
    write_json(work / "extraction_validation.json", state)
    reason = "Entity extraction used the explicit low-precision heuristic fallback; formal result is partial."
    log_issue(work, "heuristic_fallback", reason, "warning", "extract")
    update_run_state(work, status="partial", extraction_mode="heuristic", partial_reasons=[reason])
    checkpoint(work, "extract_heuristic", "partial", entity_count=len(raw["entities"]))
    return raw


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "validate", "record-call", "heuristic"])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--stage", default="entity")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            batches = prepare(args.work)
            result = {"status": "complete", "batches": len(batches)}
        elif args.command == "validate":
            raw = validate(args.work, args.retry)
            result = {"status": raw["status"], "entities": len(raw["entities"]),
                      "dropped_batches": raw["dropped_batches"]}
        elif args.command == "heuristic":
            if args.retry:
                raise PipelineError("--retry is only valid with validate")
            raw = heuristic(args.work)
            result = {"status": "partial", "mode": "heuristic", "entities": len(raw["entities"])}
        else:
            if args.stage != "entity":
                raise PipelineError("extract.py record-call requires --stage entity")
            calls = record_model_call(args.work, "entity")
            result = {"status": "recorded", "calls": calls}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        partial = (args.command == "record-call" and "budget" in str(exc)) or "one retry is available" in str(exc)
        failure_result(args.work, None, "extract", str(exc), status="partial" if partial else "failed")
        print(json.dumps({"status": "partial" if partial else "failed", "error": str(exc)},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
