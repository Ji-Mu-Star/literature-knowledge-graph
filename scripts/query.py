#!/usr/bin/env python3
"""Run deterministic evidence, directed-path, comparison, and relation queries."""
from __future__ import annotations

import argparse
import json
from collections import deque
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from common import (
    PipelineError, checkpoint, graph_node, log_issue, normalize_term,
    read_json, stable_hash, write_json,
)


def matching_nodes(graph: Dict[str, Any], value: str, source_id: Optional[str] = None) -> List[Dict[str, Any]]:
    target = normalize_term(value)
    result = []
    for node in graph.get("nodes", []):
        if source_id and source_id not in node.get("source_ids", []):
            continue
        names = [node.get("node_id", ""), node.get("canonical_name", "")] + node.get("aliases", [])
        if value == node.get("node_id") or target in {normalize_term(name) for name in names}:
            result.append(node)
    return sorted(result, key=lambda node: node["node_id"])


def unique_evidence(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    unique = {}
    for item in items:
        unique[json.dumps(item, ensure_ascii=False, sort_keys=True)] = item
    return [unique[key] for key in sorted(unique)]


def subgraph(graph: Dict[str, Any], node_ids: Set[str], edge_ids: Set[str]) -> Dict[str, Any]:
    return {
        "nodes": [node for node in graph.get("nodes", []) if node["node_id"] in node_ids],
        "edges": [edge for edge in graph.get("edges", []) if edge["edge_id"] in edge_ids],
    }


def base_result(graph: Dict[str, Any], request: Dict[str, Any], query_type: str) -> Dict[str, Any]:
    return {
        "query_id": "Q" + stable_hash({"type": query_type, "request": request}, 12),
        "query_type": query_type, "statement": request, "status": "no_result", "results": [],
        "result_subgraph": {"nodes": [], "edges": []}, "evidence": [],
    }


def finish(result: Dict[str, Any], graph: Dict[str, Any], node_ids: Set[str], edge_ids: Set[str],
           evidence: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    result["result_subgraph"] = subgraph(graph, node_ids, edge_ids)
    result["evidence"] = unique_evidence(evidence)
    result["status"] = "ok" if result["results"] else "no_result"
    if result["status"] == "no_result":
        result["no_result"] = {
            "reason": "No matching result exists in the supplied graph; no external fact was inferred.",
            "search_scope": search_scope(graph, result["statement"]),
        }
    return result


def search_scope(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "node_count": len(graph.get("nodes", [])), "edge_count": len(graph.get("edges", [])),
        "source_ids": sorted({source for node in graph.get("nodes", []) for source in node.get("source_ids", [])}),
        "node_names_and_aliases": sorted({name for node in graph.get("nodes", []) for name in
                                          [node.get("canonical_name", "")] + node.get("aliases", []) if name},
                                         key=lambda value: (normalize_term(value), value)),
        "relation_types": sorted({edge.get("type") for edge in graph.get("edges", []) if edge.get("type")}),
        "filters": request,
        "note": "The entire supplied graph was searched; no external corpus or hidden index was used.",
    }


def entity_evidence(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    result = base_result(graph, request, "entity_evidence")
    name = request.get("name", request.get("entity"))
    if not isinstance(name, str) or not name:
        raise PipelineError("entity_evidence requires a non-empty name")
    nodes = matching_nodes(graph, name, request.get("source_id"))
    node_ids = {node["node_id"] for node in nodes}
    edge_ids = {edge["edge_id"] for edge in graph.get("edges", [])
                if edge["from"] in node_ids or edge["to"] in node_ids}
    result["results"] = [{
        "node_id": node["node_id"], "canonical_name": node["canonical_name"],
        "matched_name": name, "aliases": node.get("aliases", []), "source_ids": node.get("source_ids", []),
        "occurrences": node.get("occurrences", []),
    } for node in nodes]
    evidence = [item for node in nodes for item in node.get("occurrences", [])]
    evidence.extend(item for edge in graph.get("edges", []) if edge["edge_id"] in edge_ids
                    for item in edge.get("evidence", []))
    return finish(result, graph, node_ids, edge_ids, evidence)


def relation_path(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    result = base_result(graph, request, "relation_path")
    from_value = request.get("from")
    to_value = request.get("to")
    if not isinstance(from_value, str) or not isinstance(to_value, str):
        raise PipelineError("relation_path requires from and to entity names/aliases/node IDs")
    types = request.get("relation_types", request.get("relation_type"))
    if isinstance(types, str):
        types = [types]
    if types is not None and (not isinstance(types, list) or not all(isinstance(item, str) for item in types)):
        raise PipelineError("relation_types must be a string or list of strings")
    type_set = set(types) if types else None
    max_depth = request.get("max_depth", 3)
    if not isinstance(max_depth, int) or isinstance(max_depth, bool) or not 1 <= max_depth <= 8:
        raise PipelineError("max_depth must be an integer from 1 to 8")
    starts = matching_nodes(graph, from_value, request.get("source_id"))
    targets = {node["node_id"] for node in matching_nodes(graph, to_value, request.get("source_id"))}
    edges = sorted((edge for edge in graph.get("edges", [])
                    if edge.get("direction") == "directed" and (type_set is None or edge["type"] in type_set)),
                   key=lambda edge: edge["edge_id"])
    adjacency: Dict[str, List[Dict[str, Any]]] = {}
    for edge in edges:
        adjacency.setdefault(edge["from"], []).append(edge)
    paths = []
    queue = deque((start["node_id"], [start["node_id"]], []) for start in starts)
    while queue:
        current, node_path, edge_path = queue.popleft()
        if current in targets and edge_path:
            paths.append({"nodes": node_path, "edges": edge_path})
            if len(paths) >= int(request.get("limit", 20)):
                break
            continue
        if len(edge_path) >= max_depth:
            continue
        for edge in adjacency.get(current, []):
            if edge["to"] in node_path:
                continue
            queue.append((edge["to"], node_path + [edge["to"]], edge_path + [edge["edge_id"]]))
    edge_by_id = {edge["edge_id"]: edge for edge in graph.get("edges", [])}
    node_ids = {node for path in paths for node in path["nodes"]}
    edge_ids = {edge for path in paths for edge in path["edges"]}
    result["results"] = [{
        "path_index": index,
        "node_path": [{"node_id": node_id, "canonical_name": graph_node(graph, node_id)["canonical_name"]}
                      for node_id in path["nodes"]],
        "edge_path": [edge_by_id[edge_id] for edge_id in path["edges"]],
        "length": len(path["edges"]),
    } for index, path in enumerate(paths, 1)]
    # Even a no-result path probe reports matched endpoints in its search scope.
    if not paths:
        result["endpoint_matches"] = {"from": [node["node_id"] for node in starts], "to": sorted(targets)}
    evidence = [item for edge_id in edge_ids for item in edge_by_id[edge_id].get("evidence", [])]
    return finish(result, graph, node_ids, edge_ids, evidence)


def cross_source_concept(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    result = base_result(graph, request, "cross_source_concept")
    name = request.get("name", request.get("concept"))
    if not isinstance(name, str) or not name:
        raise PipelineError("cross_source_concept requires name")
    nodes = matching_nodes(graph, name)
    by_source: Dict[str, List[Dict[str, Any]]] = {}
    node_ids = {node["node_id"] for node in nodes}
    selected_edges = []
    for node in nodes:
        for source_id in node.get("source_ids", []):
            relations = [edge for edge in graph.get("edges", []) if edge.get("type") != "same_concept" and
                         edge.get("source_id") == source_id and
                         (edge["from"] == node["node_id"] or edge["to"] == node["node_id"])]
            occurrences = [item for item in node.get("occurrences", []) if item["source_id"] == source_id]
            by_source.setdefault(source_id, []).append({
                "node_id": node["node_id"], "canonical_name": node["canonical_name"],
                "aliases": node.get("aliases", []), "occurrences": occurrences,
                "relations": [{"edge_id": edge["edge_id"], "type": edge["type"], "from": edge["from"],
                               "to": edge["to"], "condition": edge.get("condition"),
                               "outcome": edge.get("outcome"), "quote": edge["quote"],
                               "evidence": edge["evidence"]} for edge in relations],
            })
            selected_edges.extend(relations)
    if len(by_source) >= 2:
        result["results"] = [{"source_id": source_id, "entries": by_source[source_id]}
                             for source_id in sorted(by_source)]
        result["comparison_policy"] = "Source-specific conditions and outcomes are juxtaposed; no cross-source conclusion is synthesized."
        result["synthesis"] = None
    else:
        result["reason"] = "Fewer than two sources contain the requested concept; no cross-source comparison was made."
    edge_ids = {edge["edge_id"] for edge in selected_edges}
    evidence = [item for node in nodes for item in node.get("occurrences", [])]
    evidence.extend(item for edge in selected_edges for item in edge.get("evidence", []))
    return finish(result, graph, node_ids, edge_ids, evidence)


def relation_query(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    result = base_result(graph, request, "relation")
    relation_type = request.get("relation_type", request.get("type"))
    from_nodes = matching_nodes(graph, request["from"]) if isinstance(request.get("from"), str) else None
    to_nodes = matching_nodes(graph, request["to"]) if isinstance(request.get("to"), str) else None
    from_ids = {node["node_id"] for node in from_nodes} if from_nodes is not None else None
    to_ids = {node["node_id"] for node in to_nodes} if to_nodes is not None else None
    edges = []
    for edge in graph.get("edges", []):
        if relation_type and edge["type"] != relation_type:
            continue
        if from_ids is not None and edge["from"] not in from_ids:
            continue
        if to_ids is not None and edge["to"] not in to_ids:
            continue
        if request.get("source_id") and edge.get("source_id") != request["source_id"]:
            continue
        edges.append(edge)
    node_ids = {value for edge in edges for value in (edge["from"], edge["to"])}
    edge_ids = {edge["edge_id"] for edge in edges}
    result["results"] = edges
    evidence = [item for edge in edges for item in edge.get("evidence", [])]
    return finish(result, graph, node_ids, edge_ids, evidence)


def execute_query(graph: Dict[str, Any], request: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(request, dict):
        raise PipelineError("Query request must be a JSON object")
    query_type = request.get("query_type")
    if not query_type:
        if "concept" in request:
            query_type = "cross_source_concept"
        elif "relation_type" in request or "type" in request:
            query_type = "relation"
        elif "from" in request and "to" in request:
            query_type = "relation_path"
        else:
            query_type = "entity_evidence"
    handlers = {
        "entity_evidence": entity_evidence, "relation_path": relation_path,
        "cross_source_concept": cross_source_concept, "relation": relation_query,
    }
    if query_type not in handlers:
        raise PipelineError("Unsupported query_type %r; choose %s" % (query_type, ", ".join(sorted(handlers))))
    return handlers[query_type](graph, request)


def demo_queries(graph: Dict[str, Any]) -> List[Dict[str, Any]]:
    requests: List[Tuple[str, Dict[str, Any]]] = []
    nodes = sorted((node for node in graph.get("nodes", []) if node.get("occurrences")),
                   key=lambda node: (not bool(node.get("aliases")), node["node_id"]))
    if nodes:
        node = nodes[0]
        requests.append(("entity_alias_evidence", {
            "query_type": "entity_evidence", "name": node.get("aliases", [node["canonical_name"]])[0],
        }))
    ordinary = sorted((edge for edge in graph.get("edges", []) if edge.get("direction") == "directed"),
                      key=lambda edge: edge["edge_id"])
    if ordinary:
        edge = ordinary[0]
        requests.append(("typed_directed_path", {
            "query_type": "relation_path", "from": graph_node(graph, edge["from"])["canonical_name"],
            "to": graph_node(graph, edge["to"])["canonical_name"],
            "relation_types": [edge["type"]], "max_depth": 1,
        }))
    # Discover an actually shared normalized name/alias across distinct sources.
    name_groups: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for node in graph.get("nodes", []):
        for name in [node["canonical_name"]] + node.get("aliases", []):
            if normalize_term(name):
                name_groups.setdefault(normalize_term(name), []).append((name, node))
    shared = []
    for norm, entries in name_groups.items():
        sources = {source for _, node in entries for source in node.get("source_ids", [])}
        if len(sources) >= 2:
            shared.append((norm, sorted(entries, key=lambda item: (item[1]["node_id"], item[0]))[0][0]))
    if shared:
        requests.append(("cross_source_comparison", {
            "query_type": "cross_source_concept", "name": sorted(shared)[0][1],
        }))
    # Fallback keeps demo useful on graphs without a cross-source shared term.
    while len(requests) < 3 and ordinary:
        edge = ordinary[len(requests) % len(ordinary)]
        requests.append(("relation_fallback_%d" % (len(requests) + 1), {
            "query_type": "relation", "relation_type": edge["type"], "source_id": edge["source_id"],
        }))
    sentinel = "__NO_SUCH_ENTITY_9F3B7C1D__"
    while matching_nodes(graph, sentinel):
        sentinel += "X"
    requests.append(("guaranteed_no_result_probe", {"query_type": "entity_evidence", "name": sentinel}))
    results = []
    for role, request in requests:
        result = execute_query(graph, request)
        result["demo_role"] = role
        results.append(result)
    return results


def output_file(path: Path, demo: bool) -> Path:
    return path if path.suffix.casefold() == ".json" else path / ("queries.json" if demo else "query_result.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--graph", required=True, type=Path)
    run_parser.add_argument("--request", required=True, type=Path)
    run_parser.add_argument("--output", required=True, type=Path)
    demo_parser = subparsers.add_parser("demo")
    demo_parser.add_argument("--graph", required=True, type=Path)
    demo_parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    destination = output_file(args.output, args.command == "demo")
    state_dir = destination.parent
    try:
        graph = read_json(args.graph)
        if args.command == "demo":
            queries = demo_queries(graph)
            document = {"case_id": graph.get("case_id"), "queries": queries,
                        "summary": {"successful": sum(q["status"] == "ok" for q in queries),
                                    "no_result": sum(q["status"] == "no_result" for q in queries)}}
        else:
            request_document = read_json(args.request)
            requests = request_document.get("requests") if isinstance(request_document, dict) else None
            if requests is None:
                requests = [request_document]
            if not isinstance(requests, list):
                raise PipelineError("request JSON must be an object or contain a requests list")
            queries = [execute_query(graph, request) for request in requests]
            document = {"case_id": graph.get("case_id"), "queries": queries,
                        "summary": {"successful": sum(q["status"] == "ok" for q in queries),
                                    "no_result": sum(q["status"] == "no_result" for q in queries)}}
        write_json(destination, document)
        checkpoint(state_dir, "query_" + args.command, "complete", query_count=len(queries),
                   successful=document["summary"]["successful"], no_result=document["summary"]["no_result"])
        print(json.dumps({"status": "complete", "output": str(destination), **document["summary"]},
                         ensure_ascii=False))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        log_issue(state_dir, "query_failed", str(exc), "error", "query")
        checkpoint(state_dir, "query_" + args.command, "failed", error=str(exc))
        write_json(destination, {"status": "failed", "error": str(exc), "queries": []})
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
