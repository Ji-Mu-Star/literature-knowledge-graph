#!/usr/bin/env python3
"""Export JSON/Markdown/GraphML and an honest output-contract result."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from common import (
    MODEL_BUDGETS, PIPELINE_VERSION, TOTAL_MODEL_BUDGET, PipelineError, checkpoint,
    contract_required_fields, failure_result, graph_markdown, graphml_text,
    load_json_if, log_issue, model_calls, numeric_id, public_node, read_json,
    record_model_call, read_text, update_run_state, write_json, write_text,
)
from query import demo_queries


def collect_evidence(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    unique = {}
    for node in nodes:
        for item in node.get("occurrences", []):
            enriched = dict(item)
            enriched.update({"node_id": node["node_id"], "claim": node["canonical_name"]})
            unique[json.dumps(enriched, ensure_ascii=False, sort_keys=True)] = enriched
    for edge in edges:
        for item in edge.get("evidence", []):
            enriched = dict(item)
            enriched.update({
                "edge_id": edge["edge_id"],
                "claim": "%s %s %s" % (edge["from"], edge["type"], edge["to"]),
            })
            unique[json.dumps(enriched, ensure_ascii=False, sort_keys=True)] = enriched
    return [unique[key] for key in sorted(unique)]


def merge_records(document: Dict[str, Any], nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    occurrences = {
        item.get("raw_entity_id"): item
        for node in nodes for item in node.get("occurrences", []) if item.get("raw_entity_id")
    }
    records = []
    for item in document.get("merges", []):
        left, right = item.get("left_node_id"), item.get("right_node_id")
        if not left or not right:
            continue
        if item.get("alias_of"):
            kept, merged = item["alias_of"], left
        elif numeric_id(left, "E") <= numeric_id(right, "E"):
            kept, merged = left, right
        else:
            kept, merged = right, left
        basis = occurrences.get(merged, occurrences.get(kept, {}))
        records.append({
            "kept_id": kept, "merged_ids": [merged], "decision": "merged",
            "basis_source_id": basis.get("source_id"),
            "basis_paragraph": basis.get("paragraph_id"),
            "basis_quote": basis.get("quote"),
            "basis_evidence": [basis] if basis else [],
            "reason": item.get("reason", item.get("scope", "validated alignment")),
        })
    for item in document.get("kept_separate", []):
        left, right = item.get("left_node_id"), item.get("right_node_id")
        basis = occurrences.get(left, {})
        records.append({
            "kept_id": left, "merged_ids": [right] if right else [],
            "decision": "kept_separate", "basis_source_id": basis.get("source_id"),
            "basis_paragraph": basis.get("paragraph_id"), "basis_quote": basis.get("quote"),
            "basis_evidence": [basis] if basis else [],
            "reason": item.get("reason", "insufficient identity evidence"),
        })
    unique = {json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in records}
    return [unique[key] for key in sorted(unique)]


def public_provenance(document: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(document)
    papers = result.get("papers", result.get("sources", []))
    result["papers"] = [{key: paper.get(key) for key in
                         ("source_id", "doi", "title", "authors", "hash", "license")}
                        for paper in papers]
    return result


def work_issues(work: Path, reasons: List[str]) -> List[Dict[str, Any]]:
    issues = []
    path = work / "issues.log"
    if path.exists():
        for line in read_text(path).splitlines():
            try:
                issues.append(json.loads(line))
            except json.JSONDecodeError:
                issues.append({"stage": "unknown", "detail": line})
    issues.extend({"stage": "export", "detail": reason} for reason in reasons)
    unique = {json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in issues}
    return [unique[key] for key in sorted(unique)]


def run(work: Path, output: Path, finalize: bool = False) -> Dict[str, Any]:
    corpus = read_json(work / "corpus.json")
    aligned = read_json(work / "aligned.json")
    relations = read_json(work / "relations.json")
    merge_document = read_json(work / "merge_log.json")
    provenance = public_provenance(read_json(work / "provenance.json"))
    state = load_json_if(work / "run_state.json", {})
    calls = model_calls(work)
    output.mkdir(parents=True, exist_ok=True)

    reasons = sorted(set(state.get("partial_reasons", [])))
    if calls.get("over_budget"):
        reasons.append("At least one model-call budget was exceeded.")
    if not finalize:
        reasons.append("Export was not finalized; rerun export.py with --finalize.")
    reasons = sorted(set(reasons))
    status = "partial" if reasons else "success"
    nodes = [public_node(node) for node in aligned["nodes"]]
    merges = merge_records(merge_document, nodes)
    queries = demo_queries({"case_id": corpus["case_id"], "nodes": nodes,
                            "edges": relations["edges"], "conflicts": relations.get("conflicts", [])})
    change_record = load_json_if(output / "change_record.json", None)
    contract = corpus.get("output_contract", {})
    answer = load_json_if(work / "answer.json", {
        "summary": ("SYNTHETIC EXAMPLE ONLY; fabricated demonstration statements. "
                    if corpus.get("synthetic") else "") +
                   "Evidence graph generated from the supplied paragraph-indexed materials.",
        "node_count": len(nodes), "edge_count": len(relations["edges"]),
        "source_count": len(corpus.get("sources", [])),
        "comparison_scope": "Source-specific conditions and outcomes remain separate; conflicts are not adjudicated.",
    })
    # Validation runs after export and has its own report; excluding its checkpoint
    # keeps repeated in-place finalization byte-identical.
    steps = sorted({path.stem for path in (work / "checkpoints").glob("*.json") if path.stem != "validate"})
    steps.extend(step for step in ("export", "query") if step not in steps)
    if change_record is not None and "update" not in steps:
        steps.append("update")
    result: Dict[str, Any] = {
        "case_id": corpus["case_id"], "status": status,
        "status_reason": "; ".join(reasons) if reasons else "Export finalized with validated evidence.",
        "answer": answer,
        "graph_files": {"json": "graph.json", "markdown": "graph.md", "graphml": "graph.graphml"},
        "query_file": "queries.json", "queries": queries,
        "evidence": collect_evidence(nodes, relations["edges"]), "uncertainty": [],
        "merge_log": merges, "conflicts": relations.get("conflicts", []),
        "change_record": change_record, "provenance": provenance,
        "run_info": {
            "pipeline_version": PIPELINE_VERSION, "python_compatibility": "3.9+",
            "steps_completed": sorted(steps), "issues": work_issues(work, reasons),
            "model_calls": calls, "model_budgets": MODEL_BUDGETS,
            "total_soft_budget": TOTAL_MODEL_BUDGET,
            "extraction_mode": aligned.get("extraction_mode"),
            "relation_mode": relations.get("relation_mode"),
            "dropped_batches": state.get("dropped_batches", []),
        },
        "output_contract": contract,
    }
    for paper in provenance.get("papers", []):
        for field in ("doi", "title", "hash", "license"):
            if paper.get(field) in (None, "", []):
                result["uncertainty"].append({
                    "item": "%s:%s" % (paper.get("source_id"), field), "kind": "not_reported",
                    "detail": "The authoritative manifest did not provide %s for %s." % (field, paper.get("source_id")),
                })
    for record in merges:
        if record.get("decision") == "kept_separate":
            result["uncertainty"].append({
                "item": "alignment:%s:%s" % (record.get("kept_id"), ",".join(record.get("merged_ids", []))),
                "kind": "ambiguous", "detail": record.get("reason", "Identity could not be established."),
            })
    for conflict in relations.get("conflicts", []):
        result["uncertainty"].append({
            "item": "conflict:%s" % conflict.get("conflict_id", ",".join(conflict.get("edge_ids", []))),
            "kind": "source_conflict", "detail": conflict.get("reason", "Conflicting source claims retained without adjudication."),
        })
    extras = load_json_if(work / "result_extras.json", {})
    if isinstance(extras, dict):
        protected = {"case_id", "status", "evidence", "provenance", "run_info"}
        result.update({key: value for key, value in extras.items() if key not in protected})
    missing = []
    for field in contract_required_fields(contract):
        if field not in result:
            result[field] = None
            missing.append(field)
        elif result[field] is None and field in contract.get("required_non_null", []):
            missing.append(field)
    if missing:
        message = "Output-contract fields not populated: %s" % ", ".join(sorted(set(missing)))
        result["uncertainty"].append({"item": "output_contract", "kind": "not_reported", "detail": message})
        result["status"] = "partial"
        result["status_reason"] = "; ".join(result["status_reason"].split("; ") + [message])
        result["run_info"]["issues"].append({"stage": "export", "detail": message})
        log_issue(work, "output_contract_partial", message, "warning", "export")
    if change_record is None:
        result["run_info"]["issues"].append({"stage": "update", "detail": "No incremental change record was present."})

    graph = {
        "case_id": corpus["case_id"], "synthetic": corpus.get("synthetic", False),
        "nodes": nodes, "alias_records": aligned.get("alias_records", []),
        "edges": relations["edges"], "merge_log": merges,
        "conflicts": relations.get("conflicts", []), "provenance": provenance,
        "metadata": {"pipeline_version": PIPELINE_VERSION, "status": result["status"],
                     "extraction_mode": aligned.get("extraction_mode"),
                     "relation_mode": relations.get("relation_mode"),
                     "location_scheme": "JATS paragraph_id"},
    }
    write_json(output / "graph.json", graph)
    write_text(output / "graph.md", graph_markdown(graph))
    write_text(output / "graph.graphml", graphml_text(graph))
    write_json(output / "queries.json", {
        "case_id": corpus["case_id"], "queries": queries,
        "summary": {"successful": sum(q["status"] == "ok" for q in queries),
                    "no_result": sum(q["status"] == "no_result" for q in queries)},
    })
    write_json(output / "result.json", result)
    update_run_state(work, export_status=result["status"])
    checkpoint(work, "export", result["status"], finalized=finalize,
               node_count=len(nodes), edge_count=len(relations["edges"]), query_count=len(queries))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--finalize", action="store_true")
    parser.add_argument("--record-summary-call", action="store_true")
    args = parser.parse_args()
    try:
        if args.record_summary_call:
            record_model_call(args.work, "summary")
        result = run(args.work, args.output, args.finalize)
        print(json.dumps({"status": result["status"], "queries": len(result["queries"]),
                          "output": str(args.output)}, ensure_ascii=False))
        return 0
    except (PipelineError, OSError, json.JSONDecodeError) as exc:
        partial = args.record_summary_call and "budget" in str(exc)
        failure_result(args.work, args.output, "export", str(exc), status="partial" if partial else "refused")
        print(json.dumps({"status": "partial" if partial else "refused", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
