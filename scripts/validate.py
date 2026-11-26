#!/usr/bin/env python3
"""Validate the complete graph deliverable; optionally quarantine bad objects."""
from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from common import (
    ENTITY_TYPES, MODEL_BUDGETS, RELATION_TYPES, TOTAL_MODEL_BUDGET, PipelineError,
    checkpoint, contract_required_fields, failure_result, graph_markdown, graphml_text,
    load_json_if, log_issue, model_calls, numeric_id, quote_is_exact, read_json,
    read_text, schema_validate, write_json, write_text,
)
from query import demo_queries, execute_query


class Report:
    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []
        self.issues: List[Dict[str, Any]] = []

    def check(self, name: str, errors: List[str], details: Any = None) -> None:
        self.checks.append({"check": name, "status": "failed" if errors else "passed",
                            "error_count": len(errors), "details": details})
        for message in errors:
            self.issues.append({"check": name, "message": message, "repairable": False})

    def object_issue(self, check: str, kind: str, object_id: str, message: str) -> None:
        self.issues.append({"check": check, "kind": kind, "object_id": object_id,
                            "message": message, "repairable": True})

    def finish(self, case_id: Optional[str]) -> Dict[str, Any]:
        return {"case_id": case_id, "status": "failed" if self.issues else "complete",
                "error_count": len(self.issues), "checks": self.checks, "errors": self.issues,
                "summary": {"passed_checks": sum(item["status"] == "passed" for item in self.checks),
                            "failed_checks": sum(item["status"] == "failed" for item in self.checks)}}


def object_errors(report: Report, check: str, kind: str, object_id: str, errors: List[str]) -> None:
    matching = [item for item in report.checks if item["check"] == check]
    if not matching:
        report.checks.append({"check": check, "status": "failed" if errors else "passed",
                              "error_count": len(errors)})
    else:
        matching[0]["error_count"] += len(errors)
        if errors:
            matching[0]["status"] = "failed"
    for message in errors:
        report.object_issue(check, kind, object_id, message)


def validate_graph(graph: Dict[str, Any], corpus: Dict[str, Any], schema_dir: Path,
                   report: Report) -> None:
    node_schema = read_json(schema_dir / "node.schema.json")
    edge_schema = read_json(schema_dir / "edge.schema.json")
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])
    node_ids = [node.get("node_id", "") for node in nodes]
    duplicate_ids = sorted({value for value in node_ids if node_ids.count(value) > 1})
    report.check("unique_node_ids", ["duplicate node IDs: %s" % ", ".join(duplicate_ids)] if duplicate_ids else [],
                 {"node_count": len(nodes)})
    known = set(node_ids)
    alias_errors = ["alias_of points to a missing node: %r" % record.get("alias_of")
                    for record in graph.get("alias_records", []) if record.get("alias_of") not in known]
    report.check("alias_of_references", alias_errors,
                 {"alias_count": len(graph.get("alias_records", []))})
    node_count_errors = 0
    for node in nodes:
        node_id = node.get("node_id", "<missing>")
        errors = schema_validate(node, node_schema, "$node[%s]" % node_id)
        for occurrence in node.get("occurrences", []):
            if not all(isinstance(occurrence.get(key), str) for key in ("source_id", "paragraph_id", "quote")):
                errors.append("occurrence has malformed location/quote")
                continue
            if not quote_is_exact(corpus, occurrence["source_id"], occurrence["paragraph_id"], occurrence["quote"]):
                errors.append("occurrence quote is not an exact source_id+paragraph_id substring")
            surface = occurrence.get("surface")
            if surface is not None and surface not in occurrence["quote"]:
                errors.append("occurrence surface is not an exact quote substring")
        object_errors(report, "node_schema_and_quotes", "node", node_id, errors)
        node_count_errors += len(errors)
    if not any(item["check"] == "node_schema_and_quotes" for item in report.checks):
        report.check("node_schema_and_quotes", [], {"node_count": len(nodes)})

    edge_ids = [edge.get("edge_id", "") for edge in edges]
    duplicates = sorted({value for value in edge_ids if edge_ids.count(value) > 1})
    report.check("unique_edge_ids", ["duplicate edge IDs: %s" % ", ".join(duplicates)] if duplicates else [],
                 {"edge_count": len(edges)})
    for edge in edges:
        edge_id = edge.get("edge_id", "<missing>")
        errors = schema_validate(edge, edge_schema, "$edge[%s]" % edge_id)
        if edge.get("from") not in known or edge.get("to") not in known:
            errors.append("dangling from/to node reference")
        source_id, paragraph_id, quote = edge.get("source_id"), edge.get("paragraph_id"), edge.get("quote")
        if all(isinstance(value, str) for value in (source_id, paragraph_id, quote)):
            if not quote_is_exact(corpus, source_id, paragraph_id, quote):
                errors.append("top-level quote is not an exact source_id+paragraph_id substring")
        else:
            errors.append("top-level source_id/paragraph_id/quote malformed")
        for key in ("condition", "outcome"):
            value = edge.get(key)
            if value is not None and (not isinstance(value, str) or value not in quote):
                errors.append("%s is not an exact quote substring" % key)
        evidence = edge.get("evidence", [])
        sources = set()
        for item in evidence if isinstance(evidence, list) else []:
            if not all(isinstance(item.get(key), str) for key in ("source_id", "paragraph_id", "quote")):
                errors.append("malformed evidence item")
                continue
            if not quote_is_exact(corpus, item["source_id"], item["paragraph_id"], item["quote"]):
                errors.append("evidence quote is not exact")
            sources.add(item["source_id"])
        if edge.get("type") == "same_concept":
            if edge.get("direction") != "undirected":
                errors.append("same_concept must be undirected")
            if len(evidence) != 2 or len(sources) != 2:
                errors.append("cross-source same_concept needs exactly two different-source evidence records")
        else:
            if edge.get("direction") != "directed":
                errors.append("ordinary relation must be directed")
            if sources != {source_id}:
                errors.append("ordinary relation must have exactly one evidence source")
        object_errors(report, "edge_schema_quotes_and_references", "edge", edge_id, errors)
    if not any(item["check"] == "edge_schema_quotes_and_references" for item in report.checks):
        report.check("edge_schema_quotes_and_references", [], {"edge_count": len(edges)})


def validate_graphml(output: Path, graph: Dict[str, Any], report: Report) -> None:
    errors = []
    path = output / "graph.graphml"
    try:
        root = ET.fromstring(read_text(path))
        ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
        xml_nodes = {element.attrib.get("id") for element in root.findall(".//g:node", ns)}
        xml_edges = {element.attrib.get("id") for element in root.findall(".//g:edge", ns)}
        expected_nodes = {node["node_id"] for node in graph.get("nodes", [])}
        expected_edges = {edge["edge_id"] for edge in graph.get("edges", [])}
        if xml_nodes != expected_nodes:
            errors.append("GraphML node IDs differ from graph.json")
        if xml_edges != expected_edges:
            errors.append("GraphML edge IDs differ from graph.json")
        for element in root.findall(".//g:edge", ns):
            if element.attrib.get("source") not in xml_nodes or element.attrib.get("target") not in xml_nodes:
                errors.append("GraphML contains a dangling edge")
                break
    except (PipelineError, ET.ParseError) as exc:
        errors.append(str(exc))
    report.check("graphml_xml_and_ids", errors)


def validate_result(output: Path, corpus: Dict[str, Any], graph: Dict[str, Any], schema_dir: Path,
                    report: Report) -> None:
    result = read_json(output / "result.json")
    errors = schema_validate(result, read_json(schema_dir / "result.schema.json"), "$result")
    for field in contract_required_fields(corpus.get("output_contract", {})):
        if field not in result:
            errors.append("output-contract field missing: %s" % field)
    for filename in result.get("graph_files", {}).values():
        if not isinstance(filename, str) or not (output / filename).is_file():
            errors.append("declared graph file is missing: %r" % filename)
    if graph.get("metadata", {}).get("extraction_mode") == "heuristic" and result.get("status") == "success":
        errors.append("heuristic run was incorrectly marked success")
    if result.get("case_id") != corpus.get("case_id"):
        errors.append("result case_id differs from corpus")
    if "merge_log" not in graph:
        errors.append("graph merge_log is missing")
    if not isinstance(result.get("provenance", {}).get("papers"), list):
        errors.append("provenance.papers must be a list")
    run_info = result.get("run_info", {})
    if not isinstance(run_info.get("steps_completed"), list) or not isinstance(run_info.get("issues"), list):
        errors.append("run_info requires steps_completed and issues lists")
    for item in result.get("uncertainty", []):
        if not isinstance(item, dict) or item.get("kind") not in ("not_reported", "ambiguous", "source_conflict"):
            errors.append("uncertainty entries require item, kind and detail")
    report.check("result_schema_and_output_contract", errors,
                 {"status": result.get("status"), "required_fields": contract_required_fields(corpus.get("output_contract", {}))})


def validate_queries(output: Path, graph: Dict[str, Any], report: Report) -> None:
    errors = []
    document = read_json(output / "queries.json")
    queries = document.get("queries", [])
    successful = [query for query in queries if query.get("status") == "ok" and query.get("results")]
    no_result = [query for query in queries if query.get("status") == "no_result"]
    if len(successful) < 3:
        errors.append("demo has fewer than three non-empty query results")
    if len(no_result) < 1:
        errors.append("demo lacks a no-result probe")
    for query in no_result:
        scope = query.get("no_result", {}).get("search_scope")
        if not isinstance(scope, dict) or not all(key in scope for key in
                                                 ("node_count", "edge_count", "node_names_and_aliases", "filters")):
            errors.append("no-result query %s lacks its search scope" % query.get("query_id"))
    for query in queries:
        try:
            recomputed = execute_query(graph, query["statement"])
            if recomputed["status"] != query.get("status") or recomputed["results"] != query.get("results"):
                errors.append("stored query differs from deterministic recomputation: %s" % query.get("query_id"))
        except (PipelineError, KeyError) as exc:
            errors.append("query statement cannot be recomputed: %s" % exc)
    report.check("three_plus_one_queries", errors, {"successful": len(successful), "no_result": len(no_result)})


def validate_incremental(work: Path, output: Path, report: Report) -> None:
    validation_path = work / "incremental" / "validation.json"
    change_path = output / "change_record.json"
    if not validation_path.exists() and not change_path.exists():
        report.check("incremental_record", [], {"status": "not_present_optional_for_base_only_runs"})
        return
    errors = []
    try:
        base = read_json(work / "incremental" / "baseline.graph.json")
        updated = read_json(work / "incremental" / "updated.graph.json")
        validation = read_json(validation_path)
        change = read_json(change_path)
        base_ids = {node["node_id"] for node in base.get("nodes", [])}
        updated_ids = {node["node_id"] for node in updated.get("nodes", [])}
        if not base_ids.issubset(updated_ids):
            errors.append("incremental update failed to preserve base IDs")
        if validation.get("status") != "complete" or validation.get("errors"):
            errors.append("incremental validation.json is not clean")
        for key in ("merge", "conflict", "unchanged", "added", "id_allocation"):
            if key not in change:
                errors.append("change_record lacks %s details" % key)
        max_base = change.get("id_allocation", {}).get("max_base_E_number", 0)
        for node_id in change.get("id_allocation", {}).get("new_node_ids", []):
            if numeric_id(node_id, "E") <= max_base:
                errors.append("incremental ID reuse or non-monotonic allocation: %s" % node_id)
        result = read_json(output / "result.json")
        if result.get("change_record") != change:
            errors.append("result.json change_record is stale; rerun export after update")
    except (PipelineError, KeyError, TypeError) as exc:
        errors.append(str(exc))
    report.check("incremental_record", errors)


def validate_budgets(work: Path, report: Report) -> None:
    calls = model_calls(work)
    errors = []
    for stage, budget in MODEL_BUDGETS.items():
        if calls.get("counts", {}).get(stage, 0) > budget:
            errors.append("%s call count exceeds %d" % (stage, budget))
    if calls.get("total", 0) > TOTAL_MODEL_BUDGET:
        errors.append("total model calls exceed %d" % TOTAL_MODEL_BUDGET)
    report.check("model_call_budget_accounting", errors, calls)


def validate_no_current_time(output: Path, report: Report) -> None:
    errors = []
    forbidden = {"current_time", "created_at", "updated_at", "timestamp", "run_timestamp"}

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in forbidden:
                    errors.append("time-varying field %s.%s is forbidden" % (path, key))
                visit(item, path + "." + key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, "%s[%d]" % (path, index))

    for filename in ("graph.json", "queries.json", "result.json"):
        visit(read_json(output / filename), filename)
    report.check("idempotent_no_current_time", errors)


def validate_all(work: Path, output: Path, schema_dir: Path) -> Dict[str, Any]:
    report = Report()
    case_id = None
    required = [work / "corpus.json", output / "graph.json", output / "result.json", output / "queries.json"]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        report.check("required_files", ["missing: %s" % path for path in missing])
        return report.finish(case_id)
    try:
        corpus = read_json(work / "corpus.json")
        graph = read_json(output / "graph.json")
        case_id = corpus.get("case_id")
        validate_graph(graph, corpus, schema_dir, report)
        validate_graphml(output, graph, report)
        validate_result(output, corpus, graph, schema_dir, report)
        validate_queries(output, graph, report)
        validate_incremental(work, output, report)
        validate_budgets(work, report)
        validate_no_current_time(output, report)
    except (PipelineError, KeyError, TypeError, AttributeError) as exc:
        report.check("validation_execution", [str(exc)])
    return report.finish(case_id)


def repair(work: Path, output: Path, initial: Dict[str, Any]) -> Dict[str, Any]:
    graph = read_json(output / "graph.json")
    corpus = read_json(work / "corpus.json")
    node_ids = {issue["object_id"] for issue in initial["errors"]
                if issue.get("repairable") and issue.get("kind") == "node"}
    edge_ids = {issue["object_id"] for issue in initial["errors"]
                if issue.get("repairable") and issue.get("kind") == "edge"}
    # Dependent edges are quarantined too; nothing with dangling references is kept.
    changed = True
    while changed:
        changed = False
        for edge in graph.get("edges", []):
            if edge["edge_id"] not in edge_ids and (edge["from"] in node_ids or edge["to"] in node_ids):
                edge_ids.add(edge["edge_id"])
                changed = True
    if not node_ids and not edge_ids:
        return {"status": "not_repairable", "quarantined_nodes": [], "quarantined_edges": []}
    quarantined_nodes = [node for node in graph["nodes"] if node["node_id"] in node_ids]
    quarantined_edges = [edge for edge in graph["edges"] if edge["edge_id"] in edge_ids]
    quarantine = {
        "case_id": graph.get("case_id"), "reason": "Objects failed validation and were explicitly quarantined; no silent repair.",
        "initial_errors": initial["errors"], "nodes": quarantined_nodes, "edges": quarantined_edges,
    }
    write_json(output / "quarantine.json", quarantine)
    write_json(work / "quarantine" / "quarantine.json", quarantine)
    graph["nodes"] = [node for node in graph["nodes"] if node["node_id"] not in node_ids]
    graph["alias_records"] = [record for record in graph.get("alias_records", [])
                              if record.get("alias_of") not in node_ids]
    graph["edges"] = [edge for edge in graph["edges"] if edge["edge_id"] not in edge_ids]
    graph["metadata"] = dict(graph.get("metadata", {}), status="partial", quarantined=True)
    graph["conflicts"] = [conflict for conflict in graph.get("conflicts", [])
                          if not node_ids.intersection(conflict.get("node_ids", [])) and
                          not edge_ids.intersection(conflict.get("edge_ids", []))]
    write_json(output / "graph.json", graph)
    write_text(output / "graph.md", graph_markdown(graph))
    write_text(output / "graph.graphml", graphml_text(graph))
    queries = demo_queries(graph)
    write_json(output / "queries.json", {"case_id": graph.get("case_id"), "queries": queries,
               "summary": {"successful": sum(query["status"] == "ok" for query in queries),
                           "no_result": sum(query["status"] == "no_result" for query in queries)}})
    result = read_json(output / "result.json")
    result["queries"] = queries
    result["status"] = "partial"
    message = "Validation quarantined %d nodes and %d edges; see quarantine.json." % (len(node_ids), len(edge_ids))
    result.setdefault("run_info", {}).setdefault("issues", []).append({"stage": "validate", "detail": message})
    result["status_reason"] = "; ".join([result.get("status_reason", ""), message]).strip("; ")
    # Rebuild result evidence exclusively from surviving objects.
    evidence = []
    for node in graph["nodes"]:
        evidence.extend(dict(item, node_id=node["node_id"]) for item in node.get("occurrences", []))
    for edge in graph["edges"]:
        evidence.extend(dict(item, edge_id=edge["edge_id"]) for item in edge.get("evidence", []))
    result["evidence"] = evidence
    result["conflicts"] = graph["conflicts"]
    result["quarantine"] = "quarantine.json"
    write_json(output / "result.json", result)
    log_issue(work, "objects_quarantined", "Invalid graph objects were quarantined during repair", "error",
              "validate", {"nodes": sorted(node_ids), "edges": sorted(edge_ids)})
    return {"status": "repaired", "quarantined_nodes": sorted(node_ids), "quarantined_edges": sorted(edge_ids)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    schema_dir = Path(__file__).resolve().parent.parent / "schema"
    try:
        initial = validate_all(args.work, args.output, schema_dir)
        report = initial
        repair_details = None
        if args.repair and initial["errors"]:
            repair_details = repair(args.work, args.output, initial)
            if repair_details["status"] == "repaired":
                report = validate_all(args.work, args.output, schema_dir)
                report["repair"] = repair_details
                report["initial_error_count"] = initial["error_count"]
                if not report["errors"]:
                    report["status"] = "repaired"
        write_json(args.output / "validation_report.json", report)
        checkpoint(args.work, "validate", report["status"], error_count=report["error_count"],
                   repair=repair_details)
        print(json.dumps({"status": report["status"], "errors": report["error_count"],
                          "report": str(args.output / "validation_report.json")}, ensure_ascii=False))
        return 2 if report["errors"] else 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        report = {"status": "failed", "error_count": 1,
                  "errors": [{"check": "validation_execution", "message": str(exc), "repairable": False}],
                  "checks": []}
        write_json(args.output / "validation_report.json", report)
        failure_result(args.work, args.output, "validate", str(exc))
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
