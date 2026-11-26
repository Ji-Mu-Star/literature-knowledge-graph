#!/usr/bin/env python3
"""Prepare, validate, or heuristically extract verbatim-anchored relations."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from common import (
    ATTRIBUTIONS, EVIDENCE_STRENGTHS, RELATION_TYPES, PipelineError, checkpoint,
    clean_generated_files, evidence_item, extract_records, failure_result,
    log_issue, make_batches, normalize_term, paragraph_map, quote_is_exact,
    read_json, record_model_call, sentence_spans, source_order, update_run_state,
    write_json,
)
from extract import corpus_paragraphs

RESPONSE_CONTRACT = {
    "edges": [{
        "type": "uses/compares/outperforms/supports/contradicts/measures/achieves/same_concept",
        "from": "existing E node_id", "to": "existing E node_id",
        "direction": "directed (or undirected only for same_concept)",
        "condition": "null or an exact quote substring; never inferred",
        "outcome": "null or an exact quote substring",
        "source_id": "single source for ordinary edges",
        "paragraph_id": "JATS paragraph_id", "quote": "exact paragraph substring",
        "evidence_strength": "direct/qualified/reported",
        "attribution": "author_claim/cited_claim/unknown",
        "evidence": [{"source_id": "S", "paragraph_id": "P", "quote": "exact"}],
    }]
}


def prepare(work: Path) -> List[Dict[str, Any]]:
    corpus = read_json(work / "corpus.json")
    aligned = read_json(work / "aligned.json")
    occurrence_nodes: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for node in aligned["nodes"]:
        for occurrence in node.get("occurrences", []):
            key = (occurrence["source_id"], occurrence["paragraph_id"])
            occurrence_nodes.setdefault(key, []).append({
                "node_id": node["node_id"], "canonical_name": node["canonical_name"],
                "entity_type": node["entity_type"], "aliases": node.get("aliases", []),
            })
    batches = make_batches("relation", corpus_paragraphs(corpus), max_chars=4500, max_batches=20)
    directory = work / "relation_batches"
    clean_generated_files(directory)
    for batch in batches:
        batch["case_id"] = corpus["case_id"]
        batch["response_contract"] = RESPONSE_CONTRACT
        for item in batch["items"]:
            item["entities"] = sorted(occurrence_nodes.get((item["source_id"], item["paragraph_id"]), []),
                                      key=lambda node: node["node_id"])
        write_json(directory / (batch["batch_id"] + ".json"), batch)
    clean_generated_files(work / "relation_retry_requests")
    state = {"status": "prepared", "mode": None, "batch_count": len(batches),
             "batch_ids": [batch["batch_id"] for batch in batches], "dropped_batches": []}
    write_json(work / "relation_state.json", state)
    checkpoint(work, "relations_prepare", "complete", batch_count=len(batches))
    return batches


def validate_evidence(evidence: Any, corpus: Dict[str, Any]) -> List[str]:
    errors = []
    if not isinstance(evidence, list) or not evidence:
        return ["evidence must be a non-empty list"]
    for index, item in enumerate(evidence):
        if not isinstance(item, dict):
            errors.append("evidence[%d] must be an object" % index)
            continue
        for key in ("source_id", "paragraph_id", "quote"):
            if not isinstance(item.get(key), str) or not item[key]:
                errors.append("evidence[%d].%s must be non-empty" % (index, key))
        if all(isinstance(item.get(key), str) for key in ("source_id", "paragraph_id", "quote")):
            if not quote_is_exact(corpus, item["source_id"], item["paragraph_id"], item["quote"]):
                errors.append("evidence[%d] quote is not exact" % index)
    return errors


def validate_relation(record: Dict[str, Any], batch: Dict[str, Any], corpus: Dict[str, Any],
                      nodes: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    errors = []
    required = ["type", "from", "to", "direction", "condition", "source_id", "paragraph_id",
                "quote", "evidence_strength", "evidence"]
    for key in required:
        if key not in record:
            errors.append("missing %s" % key)
    if errors:
        return {}, errors
    relation_type = record["type"]
    if relation_type not in RELATION_TYPES:
        errors.append("invalid relation type %r" % relation_type)
    if record["from"] not in nodes or record["to"] not in nodes:
        errors.append("from/to must reference existing aligned nodes")
    expected_direction = "undirected" if relation_type == "same_concept" else "directed"
    if record["direction"] != expected_direction:
        errors.append("direction must be %s for %s" % (expected_direction, relation_type))
    if record["evidence_strength"] not in EVIDENCE_STRENGTHS:
        errors.append("invalid evidence_strength")
    attribution = record.get("attribution", "unknown")
    if attribution not in ATTRIBUTIONS:
        errors.append("invalid attribution")
    for key in ("source_id", "paragraph_id", "quote"):
        if not isinstance(record[key], str) or not record[key]:
            errors.append("%s must be a non-empty string" % key)
    batch_texts = {(item["source_id"], item["paragraph_id"]): item["text"] for item in batch["items"]}
    designated_text = batch_texts.get((record["source_id"], record["paragraph_id"]))
    if designated_text is None:
        errors.append("top-level source_id+paragraph_id is not in this relation batch")
    elif isinstance(record["quote"], str) and record["quote"] not in designated_text:
        errors.append("top-level quote is not an exact designated-paragraph substring")
    for key in ("condition", "outcome"):
        value = record.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            errors.append("%s must be null or a non-empty original substring" % key)
        elif isinstance(value, str) and isinstance(record.get("quote"), str) and value not in record["quote"]:
            errors.append("%s is not an exact substring of quote" % key)
    errors.extend(validate_evidence(record.get("evidence"), corpus))
    evidence = record.get("evidence") if isinstance(record.get("evidence"), list) else []
    if relation_type == "same_concept":
        if len(evidence) != 2 or len({item.get("source_id") for item in evidence}) != 2:
            errors.append("same_concept requires exactly two evidence records from different sources")
        if record["from"] == record["to"]:
            errors.append("same_concept must connect distinct node instances")
        for endpoint in (record["from"], record["to"]):
            if endpoint in nodes and not any(
                    item.get("source_id") in nodes[endpoint].get("source_ids", []) and
                    item.get("node_id") in (None, endpoint) for item in evidence):
                errors.append("same_concept evidence does not bind endpoint %s to its source" % endpoint)
    else:
        evidence_sources = {item.get("source_id") for item in evidence}
        if evidence_sources != {record["source_id"]}:
            errors.append("ordinary edges must have evidence from exactly their single source")
        if record["from"] in nodes and record["source_id"] not in nodes[record["from"]].get("source_ids", []):
            errors.append("from node has no occurrence in edge source")
        if record["to"] in nodes and record["source_id"] not in nodes[record["to"]].get("source_ids", []):
            errors.append("to node has no occurrence in edge source")
    if evidence and not any(item.get("source_id") == record["source_id"] and
                            item.get("paragraph_id") == record["paragraph_id"] and
                            item.get("quote") == record["quote"] for item in evidence):
        errors.append("top-level location and quote must occur in evidence")
    if errors:
        return {}, errors
    clean = {
        "type": relation_type, "from": record["from"], "to": record["to"],
        "direction": record["direction"], "condition": record["condition"],
        "outcome": record.get("outcome"), "source_id": record["source_id"],
        "paragraph_id": record["paragraph_id"], "quote": record["quote"],
        "evidence_strength": record["evidence_strength"], "attribution": attribution,
        "evidence": [dict(item) for item in evidence], "extraction_method": "model",
    }
    return clean, []


def assign_edge_ids(edges: List[Dict[str, Any]], corpus: Dict[str, Any]) -> List[Dict[str, Any]]:
    orders = source_order(corpus)
    positions = {(source["source_id"], paragraph["paragraph_id"]): index
                 for source in corpus["sources"] for index, paragraph in enumerate(source["paragraphs"])}
    unique: Dict[str, Dict[str, Any]] = {}
    for edge in edges:
        unique.setdefault(json.dumps(edge, ensure_ascii=False, sort_keys=True), edge)
    ordered = sorted(unique.values(), key=lambda edge: (
        orders.get(edge["source_id"], 9999), positions.get((edge["source_id"], edge["paragraph_id"]), 999999),
        edge["from"], edge["to"], RELATION_TYPES.index(edge["type"]), edge["quote"],
        edge.get("condition") or "", edge.get("outcome") or "",
    ))
    result = []
    for index, edge in enumerate(ordered, 1):
        item = dict(edge)
        item["edge_id"] = "R%04d" % index
        result.append(item)
    return result


def retry_request(work: Path, batch: Dict[str, Any], errors: List[str]) -> None:
    write_json(work / "relation_retry_requests" / (batch["batch_id"] + ".json"), {
        "batch_id": batch["batch_id"], "attempt": 1, "errors": errors,
        "original_batch": batch, "response_contract": RESPONSE_CONTRACT,
        "instruction": "Write one corrected response to relation_responses_retry/<batch_id>.json; "
                       "only one retry is permitted.",
    })


def detect_conflicts(edges: List[Dict[str, Any]], nodes: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for edge in edges:
        if edge["type"] not in ("supports", "contradicts"):
            continue
        if edge["from"] not in nodes or edge["to"] not in nodes:
            continue
        key = (normalize_term(nodes[edge["from"]]["canonical_name"]),
               normalize_term(nodes[edge["to"]]["canonical_name"]))
        groups.setdefault(key, []).append(edge)
    conflicts = []
    for key in sorted(groups):
        group = groups[key]
        supports = [edge for edge in group if edge["type"] == "supports"]
        contradicts = [edge for edge in group if edge["type"] == "contradicts"]
        if not supports or not contradicts:
            continue
        involved = supports + contradicts
        evidence = [dict(item) for edge in involved for item in edge["evidence"]]
        conflicts.append({
            "conflict_id": "C%04d" % (len(conflicts) + 1),
            "from_concept": key[0], "to_concept": key[1],
            "edge_ids": [edge["edge_id"] for edge in involved],
            "source_ids": sorted({edge["source_id"] for edge in involved}),
            "reason": "supports and contradicts relations occur for the same normalized concept pair",
            "conditions": [{"edge_id": edge["edge_id"], "condition": edge.get("condition"),
                            "outcome": edge.get("outcome")} for edge in involved],
            "evidence": evidence, "resolution": None, "adjudicated": False,
        })
    performance = [edge for edge in edges if edge.get("type") == "outperforms"]
    seen_pairs = set()
    for left in performance:
        for right in performance:
            if left["edge_id"] == right["edge_id"] or left.get("source_id") == right.get("source_id"):
                continue
            pair = tuple(sorted((left["edge_id"], right["edge_id"])))
            if pair in seen_pairs:
                continue
            left_from = normalize_term(nodes.get(left["from"], {}).get("canonical_name", ""))
            left_to = normalize_term(nodes.get(left["to"], {}).get("canonical_name", ""))
            right_from = normalize_term(nodes.get(right["from"], {}).get("canonical_name", ""))
            right_to = normalize_term(nodes.get(right["to"], {}).get("canonical_name", ""))
            if left_from == right_to and left_to == right_from and left_from and left_to:
                seen_pairs.add(pair)
                conflicts.append({
                    "conflict_id": "C%04d" % (len(conflicts) + 1),
                    "edge_ids": [left["edge_id"], right["edge_id"]],
                    "source_ids": sorted({left["source_id"], right["source_id"]}),
                    "reason": "Cross-source outperforms relations have opposite directions for the same concept pair",
                    "conditions": [{"edge_id": edge["edge_id"], "condition": edge.get("condition"),
                                    "outcome": edge.get("outcome")} for edge in (left, right)],
                    "evidence": [dict(item) for edge in (left, right) for item in edge.get("evidence", [])],
                    "resolution": None, "adjudicated": False,
                })
    return conflicts


def finalize(work: Path, edges: List[Dict[str, Any]], status: str, mode: str,
             dropped: List[str], reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    aligned = read_json(work / "aligned.json")
    nodes = {node["node_id"]: node for node in aligned["nodes"]}
    ordinary = assign_edge_ids(edges, corpus)
    soft = aligned.get("same_concept_edges", [])
    conflicts = detect_conflicts(ordinary, nodes)
    document = {
        "case_id": corpus["case_id"], "status": status, "relation_mode": mode,
        "edges": ordinary + soft, "conflicts": conflicts, "dropped_batches": dropped,
    }
    state = {"status": status, "mode": mode, "dropped_batches": dropped,
             "relation_count": len(ordinary), "same_concept_count": len(soft), "batches": reports}
    write_json(work / "relations.json", document)
    write_json(work / "relation_state.json", state)
    write_json(work / "relation_validation.json", state)
    write_json(work / "conflicts.json", {"case_id": corpus["case_id"], "conflicts": conflicts})
    update_run_state(work, relation_mode=mode, status="partial" if status == "partial" else "relations_complete")
    checkpoint(work, "relations_validate" if mode == "model" else "relations_heuristic", status,
               relation_count=len(ordinary), same_concept_count=len(soft), dropped=dropped)
    return document


def validate(work: Path, retry: bool = False) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    aligned = read_json(work / "aligned.json")
    nodes = {node["node_id"]: node for node in aligned["nodes"]}
    batch_paths = sorted((work / "relation_batches").glob("relation-B*.json"))
    if not batch_paths:
        raise PipelineError("No relation batches; run relations.py prepare first")
    edges = []
    reports = []
    retry_needed, dropped, partial_batches = [], [], []
    for batch_path in batch_paths:
        batch = read_json(batch_path)
        batch_id = batch["batch_id"]
        primary = work / "relation_responses" / (batch_id + ".json")
        retry_path = work / "relation_responses_retry" / (batch_id + ".json")
        response_path = retry_path if retry and retry_path.exists() else primary
        errors, records = [], []
        if not response_path.exists():
            errors.append("Missing model response: %s" % response_path)
        else:
            try:
                records = extract_records(read_json(response_path), "edges")
            except PipelineError as exc:
                errors.append(str(exc))
        clean_records = []
        for index, record in enumerate(records):
            clean, record_errors = validate_relation(record, batch, corpus, nodes)
            if record_errors:
                errors.extend("edge[%d]: %s" % (index, error) for error in record_errors)
            else:
                clean_records.append(clean)
        reports.append({"batch_id": batch_id, "valid_edges": len(clean_records), "errors": errors})
        edges.extend(clean_records)
        if errors:
            retry_request(work, batch, errors)
            if retry:
                partial_batches.append(batch_id)
                if not clean_records:
                    dropped.append(batch_id)
                log_issue(work, "relation_records_dropped",
                          "Relation batch %s retained %d valid records and rejected invalid input after its single retry" %
                          (batch_id, len(clean_records)), "error", "relations", errors)
            else:
                retry_needed.append(batch_id)
    retry_needed, dropped, partial_batches = sorted(retry_needed), sorted(dropped), sorted(partial_batches)
    status = "partial" if dropped or partial_batches else ("retry_required" if retry_needed else "complete")
    if retry_needed:
        state = {"status": status, "mode": "model", "dropped_batches": [],
                 "retry_required": retry_needed, "batches": reports}
        write_json(work / "relation_validation.json", state)
        write_json(work / "relation_state.json", state)
        checkpoint(work, "relations_validate", status, retry_required=retry_needed)
        update_run_state(work, status="partial",
                         partial_reasons=["Relation responses require one correction retry"])
        raise PipelineError("Invalid or missing relation model responses; one retry is available for: %s" %
                            ", ".join(retry_needed))
    reasons = ["Relation extraction rejected invalid records or batches after retry: %s" %
               ", ".join(partial_batches)] if partial_batches else []
    if reasons:
        update_run_state(work, partial_reasons=reasons)
    return finalize(work, edges, status, "model", dropped, reports)


def mentions_for(text: str, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    mentions = []
    for node in nodes:
        names = [node["canonical_name"]] + node.get("aliases", [])
        for name in names:
            if not name:
                continue
            # Short all-capital aliases are case-sensitive to avoid treating the
            # English word "as" as an entity merely because an alias is "AS".
            flags = 0 if name.isupper() and len(name) <= 4 else re.IGNORECASE
            for match in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, flags=flags):
                mentions.append({"start": match.start(), "end": match.end(), "node_id": node["node_id"],
                                 "surface": match.group(0)})
    # Longest surface wins at an identical span; every relation still needs a verb.
    unique = {}
    for mention in mentions:
        key = (mention["start"], mention["end"], mention["node_id"])
        unique[key] = mention
    return sorted(unique.values(), key=lambda item: (item["start"], item["end"], item["node_id"]))


def condition_for(sentence: str) -> Optional[str]:
    patterns = [
        r"\bUnder\s+[^.!?;]*?\bconditions?\b",
        r"\bunder\s+[^.!?;]*?\bconditions?\b",
        r"\bwhen\s+[^.!?;]+",
        r"\bWhen\s+[^.!?;]+",
    ]
    for pattern in patterns:
        match = re.search(pattern, sentence)
        if match:
            return match.group(0)
    return None


def heuristic_relations(corpus: Dict[str, Any], aligned: Dict[str, Any]) -> List[Dict[str, Any]]:
    edges = []
    verbs = ["outperforms", "contradicts", "supports", "compares", "measures", "achieves", "uses"]
    for source in corpus["sources"]:
        source_nodes = [node for node in aligned["nodes"] if source["source_id"] in node.get("source_ids", [])]
        for paragraph in source["paragraphs"]:
            text = paragraph["text"]
            for start, end, sentence in sentence_spans(text):
                mentions = mentions_for(sentence, source_nodes)
                if len(mentions) < 2:
                    continue
                for verb in verbs:
                    for match in re.finditer(r"\b" + verb + r"\b", sentence, flags=re.IGNORECASE):
                        before = [item for item in mentions if item["end"] <= match.start()]
                        after = [item for item in mentions if item["start"] >= match.end()]
                        if not before or not after:
                            continue
                        left = max(before, key=lambda item: (item["end"], item["node_id"]))
                        right = min(after, key=lambda item: (item["start"], item["node_id"]))
                        if left["node_id"] == right["node_id"]:
                            alternatives = [item for item in after if item["node_id"] != left["node_id"]]
                            if not alternatives:
                                continue
                            right = min(alternatives, key=lambda item: (item["start"], item["node_id"]))
                        condition = condition_for(sentence)
                        tail = sentence[match.end():]
                        outcome_match = re.match(r"\s+([+-]?\d+(?:\.\d+)?%?)\b", tail)
                        if verb == "outperforms" and not outcome_match:
                            outcome_match = re.search(r"\bwith (?:a )?score of\s+([+-]?\d+(?:\.\d+)?%?)\b", tail)
                        outcome = outcome_match.group(1) if outcome_match else None
                        lower = sentence.casefold()
                        attribution = "cited_claim" if re.search(r"\bcited|reported by|according to\b", lower) else (
                            "author_claim" if re.search(r"\bwe\b|\bour\b", lower) else "unknown")
                        strength = "reported" if attribution == "cited_claim" else (
                            "qualified" if condition or re.search(r"\bmay|might|suggest|qualified\b", lower) else "direct")
                        evidence = evidence_item(source["source_id"], paragraph["paragraph_id"], sentence)
                        edges.append({
                            "type": verb, "from": left["node_id"], "to": right["node_id"],
                            "direction": "directed", "condition": condition, "outcome": outcome,
                            "source_id": source["source_id"], "paragraph_id": paragraph["paragraph_id"],
                            "quote": sentence, "evidence_strength": strength, "attribution": attribution,
                            "evidence": [evidence], "extraction_method": "heuristic",
                        })
    return edges


def heuristic(work: Path) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    aligned = read_json(work / "aligned.json")
    edges = heuristic_relations(corpus, aligned)
    document = finalize(work, edges, "partial", "heuristic", [], [])
    reason = "Relation extraction used explicit verb-pattern heuristics; co-occurrence alone created no edges; formal result is partial."
    log_issue(work, "heuristic_fallback", reason, "warning", "relations")
    update_run_state(work, partial_reasons=[reason])
    return document


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "validate", "record-call", "heuristic"])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--stage", default="relation")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            batches = prepare(args.work)
            result = {"status": "complete", "batches": len(batches)}
        elif args.command == "validate":
            document = validate(args.work, args.retry)
            result = {"status": document["status"], "edges": len(document["edges"]),
                      "dropped_batches": document["dropped_batches"]}
        elif args.command == "heuristic":
            if args.retry:
                raise PipelineError("--retry is only valid with validate")
            document = heuristic(args.work)
            result = {"status": "partial", "mode": "heuristic", "edges": len(document["edges"])}
        else:
            if args.stage != "relation":
                raise PipelineError("relations.py record-call requires --stage relation")
            calls = record_model_call(args.work, "relation")
            result = {"status": "recorded", "calls": calls}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        partial = (args.command == "record-call" and "budget" in str(exc)) or "one retry is available" in str(exc)
        failure_result(args.work, None, "relations", str(exc), status="partial" if partial else "failed")
        print(json.dumps({"status": "partial" if partial else "failed", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
