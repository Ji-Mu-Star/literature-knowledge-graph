#!/usr/bin/env python3
"""Apply a stable-ID incremental update or simulate a two-source demo update."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from common import (
    PipelineError, checkpoint, compact_aliases, failure_result, log_issue,
    normalize_term, numeric_id, public_node, quote_is_exact, read_json, write_json,
)
from relations import detect_conflicts


def clone(value: Any) -> Any:
    return copy.deepcopy(value)


def node_terms(node: Dict[str, Any]) -> set:
    return {normalize_term(value) for value in
            [node.get("canonical_name", "")] + node.get("aliases", []) if normalize_term(value)}


def source_graph(graph: Dict[str, Any], source_id: str) -> Dict[str, Any]:
    nodes = []
    for node in graph.get("nodes", []):
        if source_id not in node.get("source_ids", []):
            continue
        item = clone(node)
        item["source_ids"] = [source_id]
        item["occurrences"] = [occurrence for occurrence in node.get("occurrences", [])
                               if occurrence.get("source_id") == source_id]
        item["evidence"] = item["occurrences"]
        nodes.append(public_node(item))
    node_ids = {node["node_id"] for node in nodes}
    edges = [clone(edge) for edge in graph.get("edges", []) if edge.get("type") != "same_concept" and
             edge.get("source_id") == source_id and edge["from"] in node_ids and edge["to"] in node_ids]
    result = {key: clone(value) for key, value in graph.items() if key not in
              ("nodes", "edges", "conflicts", "provenance")}
    result.update({"nodes": nodes, "edges": edges, "conflicts": [],
                   "alias_records": [record for record in graph.get("alias_records", [])
                                     if record.get("alias_of") in node_ids and source_id in record.get("source_ids", [])],
                   "metadata": dict(graph.get("metadata", {}), simulated_single_source=source_id)})
    return result


def merge_node(base: Dict[str, Any], incoming: Dict[str, Any], target_id: str) -> Dict[str, Any]:
    result = clone(base)
    result["node_id"] = target_id
    result["aliases"] = compact_aliases(result.get("aliases", []) + incoming.get("aliases", []) +
                                        [incoming.get("canonical_name", "")], result["canonical_name"])
    occurrences = {}
    for item in result.get("occurrences", []) + incoming.get("occurrences", []):
        occurrences[json.dumps(item, ensure_ascii=False, sort_keys=True)] = clone(item)
    result["occurrences"] = [occurrences[key] for key in sorted(occurrences)]
    result["source_ids"] = sorted(set(result.get("source_ids", []) + incoming.get("source_ids", [])))
    if result.get("attribution") != incoming.get("attribution"):
        result["attribution"] = "unknown"
    if result.get("evidence_strength") != incoming.get("evidence_strength"):
        result["evidence_strength"] = "qualified"
    result["merged_ids"] = sorted(set(result.get("merged_ids", []) + incoming.get("merged_ids", [])))
    result["evidence"] = result["occurrences"]
    return public_node(result)


def allocate_update(base: Dict[str, Any], incoming: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    nodes = {node["node_id"]: clone(node) for node in base.get("nodes", [])}
    base_snapshot = clone(nodes)
    base_edges = {edge["edge_id"]: clone(edge) for edge in base.get("edges", [])}
    max_base_e = max([numeric_id(node_id, "E") for node_id in nodes] +
                     [numeric_id(value, "E") for value in base.get("metadata", {}).get("retired_ids", [])] + [0])
    next_e = max_base_e + 1
    max_edge_number = max([numeric_id(edge_id, "R") + numeric_id(edge_id, "SC") for edge_id in base_edges] + [0])
    next_edge = max_edge_number + 1
    id_map: Dict[str, str] = {}
    merged, added, kept_separate, conflict_notes = [], [], [], []
    allocated = []

    for original in sorted(incoming.get("nodes", []), key=lambda node: node["node_id"]):
        old_id = original["node_id"]
        sources = set(original.get("source_ids", []))
        same_id = nodes.get(old_id)
        target_id: Optional[str] = None
        reason = ""
        requested = original.get("merge_into")
        if requested:
            if requested not in nodes:
                raise PipelineError("Incoming merge_into references a missing base node: %s" % requested)
            if nodes[requested].get("entity_type") != original.get("entity_type"):
                raise PipelineError("Incoming merge_into has an entity-type conflict: %s" % old_id)
            if not isinstance(original.get("merge_basis"), list) or not original["merge_basis"]:
                raise PipelineError("Incoming merge_into requires non-empty merge_basis evidence: %s" % old_id)
            target_id, reason = requested, "validated_incoming_merge_into"
        if target_id:
            pass
        elif same_id and same_id.get("entity_type") == original.get("entity_type") and \
                normalize_term(same_id.get("canonical_name", "")) == normalize_term(original.get("canonical_name", "")) and \
                sources.intersection(same_id.get("source_ids", [])):
            target_id, reason = old_id, "same_stable_id_with_overlapping_source"
        else:
            candidates = []
            for base_id, base_node in nodes.items():
                if base_id in id_map.values() and base_id not in base_snapshot:
                    continue
                if base_node.get("entity_type") != original.get("entity_type"):
                    continue
                if not sources.intersection(base_node.get("source_ids", [])):
                    continue
                if node_terms(base_node).intersection(node_terms(original)):
                    candidates.append(base_id)
            candidates = sorted(set(candidates), key=lambda value: numeric_id(value, "E"))
            if len(candidates) == 1:
                target_id, reason = candidates[0], "same_source_alias_or_normalization"
            elif len(candidates) > 1:
                conflict_notes.append({
                    "type": "ambiguous_same_source_match", "incoming_node_id": old_id,
                    "base_node_ids": candidates, "resolution": "new_ID_assigned_no_merge",
                })
        if target_id:
            before = json.dumps(nodes[target_id], sort_keys=True)
            nodes[target_id] = merge_node(nodes[target_id], original, target_id)
            id_map[old_id] = target_id
            merged.append({"incoming_node_id": old_id, "base_node_id": target_id, "survivor_id": target_id,
                           "reason": reason, "changed": before != json.dumps(nodes[target_id], sort_keys=True)})
            continue

        # Cross-source terminology matches are explicitly kept separate.
        cross_matches = [base_id for base_id, base_node in base_snapshot.items()
                         if node_terms(base_node).intersection(node_terms(original))]
        for base_id in sorted(cross_matches, key=lambda value: numeric_id(value, "E")):
            kept_separate.append({"incoming_node_id": old_id, "base_node_id": base_id,
                                  "reason": "cross_source_terminology_match_is_not_identity"})
        while "E%04d" % next_e in nodes:
            next_e += 1
        target_id = "E%04d" % next_e
        allocated.append(target_id)
        next_e += 1
        item = clone(original)
        item["node_id"] = target_id
        item["previous_node_id"] = old_id
        item["alias_of"] = None
        nodes[target_id] = public_node(item)
        id_map[old_id] = target_id
        added.append({"incoming_node_id": old_id, "new_node_id": target_id,
                      "reason": "new_instance_or_cross_source_kept_separate"})

    edges = {edge_id: clone(edge) for edge_id, edge in base_edges.items()}
    edge_unchanged = []
    edge_added = []
    edge_signatures = {
        json.dumps({key: value for key, value in edge.items() if key != "edge_id"}, sort_keys=True): edge_id
        for edge_id, edge in edges.items()
    }
    for original in sorted(incoming.get("edges", []), key=lambda edge: edge["edge_id"]):
        if original["from"] not in id_map or original["to"] not in id_map:
            conflict_notes.append({"type": "dropped_incoming_dangling_edge", "incoming_edge_id": original["edge_id"],
                                   "resolution": "quarantined_in_change_record_not_graph"})
            continue
        edge = clone(original)
        edge["from"], edge["to"] = id_map[edge["from"]], id_map[edge["to"]]
        signature = json.dumps({key: value for key, value in edge.items() if key != "edge_id"}, sort_keys=True)
        if signature in edge_signatures:
            edge_unchanged.append({"incoming_edge_id": original["edge_id"],
                                   "existing_edge_id": edge_signatures[signature]})
            continue
        old_edge_id = original["edge_id"]
        if old_edge_id in edges:
            if edge.get("type") == "same_concept":
                new_edge_id = "SC%04d" % next_edge
            else:
                new_edge_id = "R%04d" % next_edge
            while new_edge_id in edges:
                next_edge += 1
                new_edge_id = ("SC" if edge.get("type") == "same_concept" else "R") + "%04d" % next_edge
            next_edge += 1
        else:
            new_edge_id = old_edge_id
        edge["edge_id"] = new_edge_id
        edge["previous_edge_id"] = old_edge_id
        edges[new_edge_id] = edge
        edge_signatures[signature] = new_edge_id
        edge_added.append({"incoming_edge_id": old_edge_id, "new_edge_id": new_edge_id})

    updated = {key: clone(value) for key, value in base.items() if key not in ("nodes", "edges", "conflicts")}
    updated["nodes"] = [nodes[key] for key in sorted(nodes, key=lambda value: (numeric_id(value, "E"), value))]
    updated["edges"] = [edges[key] for key in sorted(edges, key=lambda value: (numeric_id(value, "R"), value))]
    updated["alias_records"] = [
        {"alias": alias, "alias_of": node["node_id"], "canonical_name": node["canonical_name"],
         "source_ids": node.get("source_ids", [])}
        for node in updated["nodes"] for alias in node.get("aliases", [])
    ]
    all_conflicts = detect_conflicts(updated["edges"], {node["node_id"]: node for node in updated["nodes"]})
    all_conflicts.extend(conflict_notes)
    updated["conflicts"] = all_conflicts
    updated["metadata"] = dict(updated.get("metadata", {}), incremental_update=True,
                               retired_ids=base.get("metadata", {}).get("retired_ids", []),
                               next_node_number=next_e)
    unchanged_nodes = []
    for node_id in sorted(base_snapshot, key=lambda value: numeric_id(value, "E")):
        if node_id in nodes:
            unchanged_nodes.append({"node_id": node_id, "id_preserved": True,
                                    "content_changed": nodes[node_id] != base_snapshot[node_id]})
    change = {
        "schema_version": "1.0", "base_case_id": base.get("case_id"),
        "incoming_case_id": incoming.get("case_id"),
        "merge": merged, "conflict": all_conflicts, "conflicts": all_conflicts,
        "unchanged": {"nodes": unchanged_nodes, "edges": edge_unchanged +
                      [{"existing_edge_id": edge_id, "id_preserved": True} for edge_id in sorted(base_edges)]},
        "added": {"nodes": added, "edges": edge_added}, "kept_separate": kept_separate,
        "id_allocation": {"max_base_E_number": max_base_e, "new_node_ids": allocated,
                          "next_E_number": next_e, "retired_ids_not_reused": True},
        "node_id_map": id_map, "adjudication": None,
    }
    change["merged"] = merged
    change["conflicted"] = all_conflicts
    change["counts"] = {
        "added": len(added) + len(edge_added), "merged": len(merged),
        "conflicted": len(all_conflicts),
        "unchanged": len(unchanged_nodes) + len(change["unchanged"]["edges"]),
    }
    return updated, change


def validate_increment(base: Dict[str, Any], updated: Dict[str, Any], change: Dict[str, Any],
                       corpus: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    errors = []
    base_ids = {node["node_id"] for node in base.get("nodes", [])}
    updated_ids = [node["node_id"] for node in updated.get("nodes", [])]
    if len(updated_ids) != len(set(updated_ids)):
        errors.append("duplicate updated node IDs")
    if not base_ids.issubset(updated_ids):
        errors.append("one or more base node IDs were not preserved")
    edge_ids = [edge["edge_id"] for edge in updated.get("edges", [])]
    if len(edge_ids) != len(set(edge_ids)):
        errors.append("duplicate updated edge IDs")
    for edge in updated.get("edges", []):
        if edge["from"] not in updated_ids or edge["to"] not in updated_ids:
            errors.append("dangling edge %s" % edge["edge_id"])
    max_base = change["id_allocation"]["max_base_E_number"]
    for node_id in change["id_allocation"]["new_node_ids"]:
        if numeric_id(node_id, "E") <= max_base:
            errors.append("new node ID did not advance beyond base maximum: %s" % node_id)
    quote_checks = "not_checked_without_corpus"
    if corpus is not None:
        quote_checks = "checked"
        for node in updated.get("nodes", []):
            for occurrence in node.get("occurrences", []):
                if not quote_is_exact(corpus, occurrence["source_id"], occurrence["paragraph_id"], occurrence["quote"]):
                    errors.append("non-verbatim node occurrence in %s" % node["node_id"])
        for edge in updated.get("edges", []):
            for evidence in edge.get("evidence", []):
                if not quote_is_exact(corpus, evidence["source_id"], evidence["paragraph_id"], evidence["quote"]):
                    errors.append("non-verbatim edge evidence in %s" % edge["edge_id"])
    return {"status": "complete" if not errors else "failed", "errors": errors,
            "base_node_ids_preserved": base_ids.issubset(updated_ids), "quote_checks": quote_checks,
            "updated_node_count": len(updated_ids), "updated_edge_count": len(edge_ids)}


def run(base: Dict[str, Any], incoming: Dict[str, Any], destination: Path, change_output: Path,
        corpus: Optional[Dict[str, Any]], mode: str) -> Dict[str, Any]:
    updated, change = allocate_update(base, incoming)
    validation = validate_increment(base, updated, change, corpus)
    change["mode"] = mode
    change["validation"] = validation
    write_json(destination / "baseline.graph.json", base)
    write_json(destination / "updated.graph.json", updated)
    write_json(destination / "validation.json", validation)
    write_json(change_output, change)
    if validation["errors"]:
        raise PipelineError("Incremental validation failed: %s" % "; ".join(validation["errors"]))
    return change


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--work", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--base-graph", type=Path)
    parser.add_argument("--incoming-graph", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    state_dir = args.work if args.demo and args.work else args.output_dir
    try:
        if args.demo:
            if not args.work or not args.output or args.base_graph or args.incoming_graph or args.output_dir:
                raise PipelineError("--demo requires --work and --output and does not accept general-update paths")
            graph = read_json(args.output.parent / "graph.json")
            corpus = read_json(args.work / "corpus.json")
            if len(corpus.get("sources", [])) < 2:
                raise PipelineError("Demo update needs two corpus sources")
            first, second = corpus["sources"][0]["source_id"], corpus["sources"][1]["source_id"]
            base, incoming = source_graph(graph, first), source_graph(graph, second)
            if not base["nodes"] or not incoming["nodes"]:
                raise PipelineError("Demo update requires non-empty first and second source subgraphs")
            destination, change_output = args.work / "incremental", args.output
        else:
            if not args.base_graph or not args.incoming_graph or not args.output_dir or args.work or args.output:
                raise PipelineError("General update requires --base-graph --incoming-graph --output-dir only")
            base, incoming = read_json(args.base_graph), read_json(args.incoming_graph)
            corpus = None
            destination = args.output_dir
            change_output = args.output_dir / "change_record.json"
        change = run(base, incoming, destination, change_output, corpus, "demo" if args.demo else "general")
        checkpoint(state_dir, "update", "complete", mode=change["mode"],
                   added_nodes=len(change["added"]["nodes"]), merged_nodes=len(change["merge"]),
                   conflicts=len(change["conflict"]))
        print(json.dumps({"status": "complete", "added_nodes": len(change["added"]["nodes"]),
                          "merged_nodes": len(change["merge"]), "conflicts": len(change["conflict"])},
                         ensure_ascii=False))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        if state_dir is not None:
            failure_result(state_dir, args.output.parent if args.demo and args.output else args.output_dir,
                           "update", str(exc))
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
