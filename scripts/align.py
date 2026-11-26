#!/usr/bin/env python3
"""Conservatively align entities and emit auditable same_concept soft edges."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from common import (
    PipelineError, compact_aliases, evidence_item, failure_result, log_issue,
    normalize_term, numeric_id, quote_is_exact, read_json, record_model_call,
    update_run_state, checkpoint, write_json,
)


class UnionFind:
    def __init__(self, values: List[str]):
        self.parent = {value: value for value in values}

    def find(self, value: str) -> str:
        parent = self.parent[value]
        if parent != value:
            self.parent[value] = self.find(parent)
        return self.parent[value]

    def union(self, left: str, right: str) -> None:
        left_root, right_root = self.find(left), self.find(right)
        if left_root == right_root:
            return
        # The lowest existing numeric ID is always the stable survivor.
        if numeric_id(left_root, "E") <= numeric_id(right_root, "E"):
            self.parent[right_root] = left_root
        else:
            self.parent[left_root] = right_root


def terms(entity: Dict[str, Any]) -> Set[str]:
    values = [entity.get("canonical_name", ""), entity.get("surface", "")] + entity.get("aliases", [])
    return {normalize_term(value) for value in values if normalize_term(value)}


def shared_identifiers(left: Dict[str, Any], right: Dict[str, Any]) -> List[Dict[str, str]]:
    left_ids = left.get("identifiers", {})
    right_ids = right.get("identifiers", {})
    return [
        {"scheme": key, "value": left_ids[key]}
        for key in sorted(set(left_ids).intersection(right_ids))
        if left_ids[key] and left_ids[key] == right_ids[key]
    ]


def conflicting_identifiers(left: Dict[str, Any], right: Dict[str, Any]) -> List[str]:
    left_ids, right_ids = left.get("identifiers", {}), right.get("identifiers", {})
    return [key for key in sorted(set(left_ids).intersection(right_ids))
            if left_ids[key] and right_ids[key] and left_ids[key] != right_ids[key]]


def discover_parenthetical_aliases(raw: List[Dict[str, Any]]) -> None:
    """Apply only explicit full-name/abbreviation patterns within each quote."""
    for entity in raw:
        quote = entity.get("quote", "")
        surface = entity.get("surface", "")
        canonical = entity.get("canonical_name", surface)
        aliases = list(entity.get("aliases", []))
        for name in {surface, canonical}:
            if not name:
                continue
            match = re.search(re.escape(name) + r"\s*\(([A-Za-z][A-Za-z0-9_-]{0,31})\)", quote)
            if match:
                aliases.append(match.group(1))
            abbreviation = re.search(r"\b([A-Z][A-Z0-9_-]{1,15})\s*\(([^)]+)\)", quote)
            if abbreviation and normalize_term(name) == normalize_term(abbreviation.group(1)):
                full_name = abbreviation.group(2).strip()
                if full_name:
                    entity["canonical_name"] = full_name
                    canonical = full_name
        entity["aliases"] = compact_aliases(aliases, entity.get("canonical_name", canonical))


def load_decisions(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        raise PipelineError("Alignment decisions file is missing: %s" % path)
    document = read_json(path)
    decisions = document.get("decisions") if isinstance(document, dict) else document
    if not isinstance(decisions, list) or not all(isinstance(item, dict) for item in decisions):
        raise PipelineError("Alignment decisions must be a list or an object with a decisions list")
    return decisions


def validate_decision(decision: Dict[str, Any], candidates: Dict[str, Dict[str, Any]],
                      pair_index: Dict[Tuple[str, str], str], corpus: Dict[str, Any]) -> Tuple[str, str]:
    candidate_id = decision.get("candidate_id")
    if candidate_id is None:
        left, right = decision.get("left_node_id"), decision.get("right_node_id")
        candidate_id = pair_index.get(tuple(sorted((left or "", right or ""))))
    if candidate_id not in candidates:
        raise PipelineError("Decision references an unknown alignment candidate: %r" % candidate_id)
    action = decision.get("decision")
    if action not in ("merge", "kept_separate"):
        raise PipelineError("Decision %s must be merge or kept_separate" % candidate_id)
    if action == "merge":
        candidate = candidates[candidate_id]
        left = candidate["left_raw"]
        right = candidate["right_raw"]
        if shared_identifiers(left, right):
            return candidate_id, action
        if decision.get("validated") is not True:
            raise PipelineError("Cross-source decision %s lacks validated=true or a shared strong identifier" %
                                candidate_id)
        evidence = decision.get("evidence")
        if not isinstance(evidence, list) or len(evidence) != 2:
            raise PipelineError("Validated merge %s requires exactly two evidence records" % candidate_id)
        sources = set()
        for item in evidence:
            if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in
                                                     ("source_id", "paragraph_id", "quote")):
                raise PipelineError("Validated merge %s has malformed evidence" % candidate_id)
            if not quote_is_exact(corpus, item["source_id"], item["paragraph_id"], item["quote"]):
                raise PipelineError("Validated merge %s has a non-verbatim evidence quote" % candidate_id)
            sources.add(item["source_id"])
        expected_sources = {left["source_id"], right["source_id"]}
        if sources != expected_sources or len(sources) != 2:
            raise PipelineError("Validated merge %s evidence must cover both different sources" % candidate_id)
        if not isinstance(decision.get("reason"), str) or not decision["reason"].strip():
            raise PipelineError("Validated merge %s requires a reason" % candidate_id)
    return candidate_id, action


def mixed_value(values: List[str], mixed: str) -> str:
    unique = sorted(set(values))
    return unique[0] if len(unique) == 1 else mixed


def run(work: Path, decisions_path: Path = None) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    raw_document = read_json(work / "entities.raw.json")
    raw = [dict(entity) for entity in raw_document.get("entities", [])]
    discover_parenthetical_aliases(raw)
    if not raw:
        raise PipelineError("No validated entities are available for alignment")
    by_id = {entity["entity_id"]: entity for entity in raw}
    if len(by_id) != len(raw):
        raise PipelineError("Duplicate raw entity IDs")
    uf = UnionFind(sorted(by_id))
    merges: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    name_conflicts: List[Dict[str, Any]] = []

    # Only within-source normalization/aliases can merge without a decision.
    for left_index, left in enumerate(raw):
        for right in raw[left_index + 1:]:
            if left["source_id"] != right["source_id"] or left["entity_type"] != right["entity_type"]:
                continue
            shared = sorted(terms(left).intersection(terms(right)))
            conflicts = conflicting_identifiers(left, right)
            if shared and conflicts:
                kept.append({"left_node_id": left["entity_id"], "right_node_id": right["entity_id"],
                             "reason": "Same-name entities have conflicting explicit identifiers: %s" % ", ".join(conflicts)})
                name_conflicts.append({"left_node_id": left["entity_id"], "right_node_id": right["entity_id"],
                                       "conflicting_identifier_schemes": conflicts,
                                       "resolution": "kept_separate_due_to_identifier_conflict"})
            elif shared:
                uf.union(left["entity_id"], right["entity_id"])
                merges.append({
                    "left_node_id": left["entity_id"], "right_node_id": right["entity_id"],
                    "scope": "within_source", "reason": "deterministic_alias_or_normalization",
                    "shared_terms": shared,
                })

    candidates: List[Dict[str, Any]] = []
    pair_index: Dict[Tuple[str, str], str] = {}
    for left_index, left in enumerate(raw):
        for right in raw[left_index + 1:]:
            if left["source_id"] == right["source_id"]:
                continue
            shared = sorted(terms(left).intersection(terms(right)))
            if not shared:
                continue
            candidate_id = "A%04d" % (len(candidates) + 1)
            candidate = {
                "candidate_id": candidate_id,
                "left_node_id": left["entity_id"], "right_node_id": right["entity_id"],
                "left_name": left["canonical_name"], "right_name": right["canonical_name"],
                "left_source_id": left["source_id"], "right_source_id": right["source_id"],
                "left_type": left["entity_type"], "right_type": right["entity_type"],
                "shared_normalized_terms": shared,
                "default_decision": "kept_separate", "final_decision": "kept_separate",
                "reason": "Cross-source terminology match is not instance identity.",
                "left_raw": left, "right_raw": right,
            }
            candidates.append(candidate)
            pair_index[tuple(sorted((left["entity_id"], right["entity_id"])))] = candidate_id
            if left["entity_type"] != right["entity_type"]:
                name_conflicts.append({
                    "candidate_id": candidate_id, "shared_terms": shared,
                    "left": {"node_id": left["entity_id"], "type": left["entity_type"]},
                    "right": {"node_id": right["entity_id"], "type": right["entity_type"]},
                    "resolution": "kept_separate_due_to_type_conflict",
                })

    candidate_by_id = {candidate["candidate_id"]: candidate for candidate in candidates}
    decisions = load_decisions(decisions_path) if decisions_path else []
    applied_decisions = []
    for decision in decisions:
        candidate_id, action = validate_decision(decision, candidate_by_id, pair_index, corpus)
        candidate = candidate_by_id[candidate_id]
        if candidate["left_type"] != candidate["right_type"] and action == "merge":
            raise PipelineError("Refusing to merge name-conflicting entity types for %s" % candidate_id)
        candidate["final_decision"] = action
        candidate["reason"] = decision.get("reason", "validated_model_decision")
        applied_decisions.append({"candidate_id": candidate_id, "decision": action,
                                  "reason": candidate["reason"]})

    for candidate in candidates:
        left, right = candidate["left_raw"], candidate["right_raw"]
        strong = shared_identifiers(left, right) if candidate["left_type"] == candidate["right_type"] else []
        if strong:
            candidate["final_decision"] = "merge"
            candidate["reason"] = "shared_strong_identifier"
            candidate["strong_identifiers"] = strong
        if candidate["final_decision"] == "merge":
            uf.union(left["entity_id"], right["entity_id"])
            merges.append({
                "left_node_id": left["entity_id"], "right_node_id": right["entity_id"],
                "scope": "cross_source", "candidate_id": candidate["candidate_id"],
                "reason": candidate["reason"],
                "strong_identifiers": strong,
            })
        else:
            kept.append({
                "candidate_id": candidate["candidate_id"], "left_node_id": left["entity_id"],
                "right_node_id": right["entity_id"], "reason": candidate["reason"],
            })

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for entity in raw:
        groups.setdefault(uf.find(entity["entity_id"]), []).append(entity)
    nodes = []
    raw_to_final: Dict[str, str] = {}
    for root in sorted(groups, key=lambda value: numeric_id(value, "E")):
        members = sorted(groups[root], key=lambda item: numeric_id(item["entity_id"], "E"))
        survivor = members[0]["entity_id"]
        canonical = members[0]["canonical_name"]
        aliases = compact_aliases(
            [value for member in members for value in
             [member.get("surface", ""), member.get("canonical_name", "")] + member.get("aliases", [])],
            canonical,
        )
        occurrences = []
        for member in members:
            evidence = member.get("evidence") or [evidence_item(
                member["source_id"], member["paragraph_id"], member["quote"], surface=member["surface"],
                attribution=member["attribution"], evidence_strength=member["evidence_strength"])]
            for item in evidence:
                enriched = dict(item)
                enriched["raw_entity_id"] = member["entity_id"]
                occurrences.append(enriched)
            raw_to_final[member["entity_id"]] = survivor
        occurrences.sort(key=lambda item: (item["source_id"], item["paragraph_id"], item["quote"],
                                           item.get("raw_entity_id", "")))
        nodes.append({
            "node_id": survivor, "canonical_name": canonical, "entity_type": members[0]["entity_type"],
            "aliases": aliases, "alias_of": None,
            "source_ids": sorted({member["source_id"] for member in members}),
            "occurrences": occurrences,
            "attribution": mixed_value([member["attribution"] for member in members], "unknown"),
            "evidence_strength": mixed_value(
                [member["evidence_strength"] for member in members], "qualified"),
            "extraction_method": raw_document.get("extraction_mode", "unknown"),
            "merged_ids": sorted(member["entity_id"] for member in members[1:]),
        })
        for member in members[1:]:
            merges.append({
                "left_node_id": member["entity_id"], "right_node_id": survivor,
                "scope": "materialized_merge", "alias_of": survivor,
                "aliases_preserved": compact_aliases([member["surface"]] + member.get("aliases", []), canonical),
            })

    # Only kept-separate cross-source candidates become soft edges.  They never
    # cause node identity merging and always carry exactly two source evidences.
    soft_edges = []
    seen_soft_pairs = set()
    for candidate in candidates:
        if candidate["final_decision"] != "kept_separate" or candidate["left_type"] != candidate["right_type"]:
            continue
        left_id = raw_to_final[candidate["left_node_id"]]
        right_id = raw_to_final[candidate["right_node_id"]]
        if left_id == right_id:
            continue
        pair = tuple(sorted((left_id, right_id)))
        if pair in seen_soft_pairs:
            continue
        seen_soft_pairs.add(pair)
        left_node = next(node for node in nodes if node["node_id"] == left_id)
        right_node = next(node for node in nodes if node["node_id"] == right_id)
        left_evidence = (left.get("evidence") or left_node["occurrences"])[0]
        right_evidence = (right.get("evidence") or right_node["occurrences"])[0]
        evidence = [
            evidence_item(left_evidence["source_id"], left_evidence["paragraph_id"], left_evidence["quote"],
                          node_id=left_id, role="terminology_match"),
            evidence_item(right_evidence["source_id"], right_evidence["paragraph_id"], right_evidence["quote"],
                          node_id=right_id, role="terminology_match"),
        ]
        soft_edges.append({
            "edge_id": "SC%04d" % (len(soft_edges) + 1), "type": "same_concept",
            "from": left_id, "to": right_id, "direction": "undirected",
            "condition": None, "alignment_note": "terminology_match_only; identity_not_asserted",
            "outcome": None, "source_id": evidence[0]["source_id"],
            "paragraph_id": evidence[0]["paragraph_id"], "quote": evidence[0]["quote"],
            "evidence_strength": "qualified", "evidence": evidence,
            "candidate_id": candidate["candidate_id"], "identity_merge": False,
        })

    alias_records = [
        {"alias": alias, "alias_of": node["node_id"], "canonical_name": node["canonical_name"],
         "source_ids": node["source_ids"]}
        for node in nodes for alias in node.get("aliases", [])
    ]
    retired = sorted({item["entity_id"] for entity_list in groups.values() for item in entity_list
                      if item["entity_id"] != uf.find(item["entity_id"])}, key=lambda value: numeric_id(value, "E"))
    public_candidates = [{key: value for key, value in candidate.items() if key not in ("left_raw", "right_raw")}
                         for candidate in candidates]
    merge_log = {
        "case_id": corpus["case_id"], "merges": merges, "kept_separate": kept,
        "alias_records": alias_records,
        "name_conflicts": name_conflicts, "applied_decisions": applied_decisions,
        "retired_ids": retired, "next_node_number": max(numeric_id(value, "E") for value in by_id) + 1,
        "id_policy": "lowest existing ID survives; retired IDs are never recycled",
    }
    aligned = {
        "case_id": corpus["case_id"], "synthetic": corpus.get("synthetic", False),
        "status": "partial" if raw_document.get("status") == "partial" else "aligned",
        "extraction_mode": raw_document.get("extraction_mode"), "nodes": nodes,
        "alias_records": alias_records, "same_concept_edges": soft_edges, "raw_to_final": raw_to_final,
        "next_node_number": merge_log["next_node_number"],
    }
    write_json(work / "aligned.json", aligned)
    write_json(work / "merge_log.json", merge_log)
    write_json(work / "alignment_candidates.json", {
        "case_id": corpus["case_id"], "candidates": public_candidates,
        "policy": "Cross-source matches default to kept_separate; same_concept is a soft edge, not a merge.",
    })
    if name_conflicts:
        log_issue(work, "same_name_type_conflicts", "Same-name type conflicts were kept separate",
                  "warning", "align", {"count": len(name_conflicts)})
    update_run_state(work, alignment_status="complete")
    checkpoint(work, "align", "complete", node_count=len(nodes), candidate_count=len(candidates),
               same_concept_edge_count=len(soft_edges), merged_count=len(retired))
    return aligned


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--decisions", type=Path)
    parser.add_argument("--record-call", action="store_true",
                        help="Record one align model call before applying decisions")
    args = parser.parse_args()
    try:
        if args.record_call:
            record_model_call(args.work, "align")
        aligned = run(args.work, args.decisions)
        print(json.dumps({"status": "complete", "nodes": len(aligned["nodes"]),
                          "same_concept_edges": len(aligned["same_concept_edges"])}, ensure_ascii=False))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        partial = args.record_call and "budget" in str(exc)
        failure_result(args.work, None, "align", str(exc), status="partial" if partial else "failed")
        print(json.dumps({"status": "partial" if partial else "failed", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
