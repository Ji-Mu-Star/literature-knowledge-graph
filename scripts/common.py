#!/usr/bin/env python3
"""Shared, standard-library utilities for the evidence-graph pipeline.

All pipeline facts are derived from the ingested corpus.  This module contains
no domain vocabulary and never supplies missing bibliographic metadata.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

PIPELINE_VERSION = "1.0"
ENTITY_TYPES = ["researcher", "material", "method", "task", "metric", "conclusion"]
ATTRIBUTIONS = ["author_claim", "cited_claim", "unknown"]
EVIDENCE_STRENGTHS = ["direct", "qualified", "reported"]
RELATION_TYPES = [
    "uses", "compares", "outperforms", "supports", "contradicts",
    "measures", "achieves", "same_concept",
]
MODEL_BUDGETS = {"entity": 20, "relation": 20, "align": 6, "summary": 6}
TOTAL_MODEL_BUDGET = 54
RESULT_FIELDS = [
    "case_id", "status", "status_reason", "answer", "graph_files", "queries",
    "evidence", "uncertainty", "merge_log", "conflicts", "change_record",
    "provenance", "run_info",
]


class PipelineError(Exception):
    """An expected, reportable pipeline failure."""


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PipelineError("Required file is missing: %s" % path)
    except UnicodeDecodeError as exc:
        raise PipelineError("File is not UTF-8: %s (%s)" % (path, exc))


def read_json(path: Path) -> Any:
    try:
        return json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise PipelineError("Invalid JSON in %s: line %s column %s: %s" % (
            path, exc.lineno, exc.colno, exc.msg))


def write_text(path: Path, text: str) -> None:
    if path.is_symlink():
        raise PipelineError("Refusing to write through a symbolic link: %s" % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_json(path: Path, value: Any) -> None:
    write_text(path, json_text(value))


def load_json_if(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return read_json(path)


def stable_hash(value: Any, length: int = 16) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:length]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def numeric_id(value: str, prefix: str) -> int:
    match = re.fullmatch(re.escape(prefix) + r"(\d+)", value or "")
    return int(match.group(1)) if match else 0


def next_id(prefix: str, number: int, width: int = 4) -> str:
    return ("%s%0" + str(width) + "d") % (prefix, number)


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_term(text: str) -> str:
    """Conservative within-paper normalization, not an identity assertion."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"[\u2010-\u2015_\-]+", " ", text)
    text = re.sub(r"[^\w\s]", "", text, flags=re.UNICODE)
    text = normalize_space(text)
    # Only a simple, terminal plural is normalized; irregular forms are untouched.
    if len(text) > 3 and text.endswith("s") and not text.endswith("ss"):
        text = text[:-1]
    return text


def compact_aliases(values: Iterable[str], canonical: Optional[str] = None) -> List[str]:
    result: List[str] = []
    seen = set()
    canonical_norm = normalize_term(canonical or "")
    for value in values:
        if not isinstance(value, str):
            continue
        value = normalize_space(value)
        norm = normalize_term(value)
        if not value or not norm or norm == canonical_norm or norm in seen:
            continue
        seen.add(norm)
        result.append(value)
    return sorted(result, key=lambda item: (normalize_term(item), item))


def source_order(corpus: Dict[str, Any]) -> Dict[str, int]:
    return {item["source_id"]: index for index, item in enumerate(corpus.get("sources", []))}


def paragraph_map(corpus: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    result = {}
    for source in corpus.get("sources", []):
        for paragraph in source.get("paragraphs", []):
            result[(source["source_id"], paragraph["paragraph_id"])] = paragraph["text"]
    return result


def quote_is_exact(corpus: Dict[str, Any], source_id: str, paragraph_id: str, quote: str) -> bool:
    text = paragraph_map(corpus).get((source_id, paragraph_id))
    return isinstance(quote, str) and bool(quote) and text is not None and quote in text


def evidence_item(source_id: str, paragraph_id: str, quote: str, **extra: Any) -> Dict[str, Any]:
    item = {"source_id": source_id, "paragraph_id": paragraph_id, "quote": quote}
    item.update(extra)
    return item


def issue_record(code: str, message: str, severity: str = "warning", stage: Optional[str] = None,
                 details: Any = None) -> Dict[str, Any]:
    record = {"code": code, "message": message, "severity": severity}
    if stage:
        record["stage"] = stage
    if details is not None:
        record["details"] = details
    return record


def log_issue(work: Path, code: str, message: str, severity: str = "warning",
              stage: Optional[str] = None, details: Any = None) -> Dict[str, Any]:
    """Append a deterministic JSONL issue once; repeated runs stay idempotent."""
    record = issue_record(code, message, severity, stage, details)
    path = work / "issues.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True)
    existing = read_text(path).splitlines() if path.exists() else []
    if line not in existing:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return record


def checkpoint(work: Path, stage: str, status: str, **details: Any) -> Dict[str, Any]:
    record = {"stage": stage, "status": status, "pipeline_version": PIPELINE_VERSION}
    record.update(details)
    work.mkdir(parents=True, exist_ok=True)
    if not (work / "issues.log").exists():
        write_text(work / "issues.log", "")
    write_json(work / "checkpoints" / (stage + ".json"), record)
    return record


def save_context(work: Path, **values: Any) -> None:
    context = load_json_if(work / "run_context.json", {})
    context.update(values)
    write_json(work / "run_context.json", context)


def context_output(work: Path) -> Optional[Path]:
    context = load_json_if(work / "run_context.json", {})
    value = context.get("output_dir")
    return Path(value) if value else None


def update_run_state(work: Path, **values: Any) -> Dict[str, Any]:
    path = work / "run_state.json"
    state = load_json_if(path, {"partial_reasons": [], "dropped_batches": []})
    for key, value in values.items():
        if key in ("partial_reasons", "dropped_batches"):
            combined = list(state.get(key, [])) + list(value)
            state[key] = sorted({json.dumps(v, sort_keys=True): v for v in combined}.values(),
                                key=lambda v: json.dumps(v, sort_keys=True))
        else:
            state[key] = value
    write_json(path, state)
    return state


def failure_result(work: Optional[Path], output: Optional[Path], stage: str, message: str,
                   case_id: Optional[str] = None, status: str = "refused") -> None:
    """Write an honest failure/partial result as early as possible."""
    if status in ("failed", "complete"):
        status = "refused" if status == "failed" else "success"
    if work is not None:
        log_issue(work, "stage_failed", message, "error", stage)
        checkpoint(work, stage, "failed", error=message)
        update_run_state(work, status=status, partial_reasons=[message])
        if output is None:
            output = context_output(work)
        if case_id is None:
            corpus = load_json_if(work / "corpus.json", {})
            case_id = corpus.get("case_id")
    if output is None:
        return
    result = {field: None for field in RESULT_FIELDS}
    result.update({
        "case_id": case_id,
        "status": status,
        "status_reason": "%s: %s" % (stage, message),
        "answer": None,
        "graph_files": {},
        "queries": [],
        "evidence": [],
        "uncertainty": [],
        "merge_log": [],
        "conflicts": [],
        "change_record": None,
        "provenance": {"papers": []},
        "run_info": {"pipeline_version": PIPELINE_VERSION, "failed_stage": stage,
                     "steps_completed": [], "issues": [{"stage": stage, "detail": message}]},
    })
    write_json(output / "result.json", result)


def model_calls(work: Path) -> Dict[str, Any]:
    return load_json_if(work / "model_calls.json", {
        "counts": {key: 0 for key in MODEL_BUDGETS}, "total": 0, "over_budget": False,
    })


def record_model_call(work: Path, stage: str) -> Dict[str, Any]:
    if stage not in MODEL_BUDGETS:
        raise PipelineError("Unknown model-call stage %r; choose %s" % (
            stage, ", ".join(sorted(MODEL_BUDGETS))))
    calls = model_calls(work)
    calls.setdefault("counts", {key: 0 for key in MODEL_BUDGETS})
    calls["counts"][stage] = int(calls["counts"].get(stage, 0)) + 1
    calls["total"] = int(calls.get("total", 0)) + 1
    reasons = []
    if calls["counts"][stage] > MODEL_BUDGETS[stage]:
        reasons.append("%s model-call budget exceeded (%d > %d)" % (
            stage, calls["counts"][stage], MODEL_BUDGETS[stage]))
    if calls["total"] > TOTAL_MODEL_BUDGET:
        reasons.append("total soft model-call budget exceeded (%d > %d)" % (
            calls["total"], TOTAL_MODEL_BUDGET))
    calls["over_budget"] = bool(reasons) or bool(calls.get("over_budget"))
    write_json(work / "model_calls.json", calls)
    if reasons:
        for reason in reasons:
            log_issue(work, "model_budget_exceeded", reason, "error", stage)
        update_run_state(work, status="partial", partial_reasons=reasons)
        raise PipelineError("; ".join(reasons) + "; result must be marked partial")
    checkpoint(work, stage + "_model_call", "recorded", counts=calls["counts"], total=calls["total"])
    return calls


def parse_output_contract(task_text: str) -> Dict[str, Any]:
    """Parse a JSON output_contract block without pretending unknown fields exist.

    Accepted forms are a heading containing ``output_contract`` followed by a
    fenced JSON object, an ``output_contract:`` line followed by fenced JSON,
    or a top-level JSON document with an ``output_contract`` member.
    """
    stripped = task_text.strip()
    try:
        document = json.loads(stripped)
        if isinstance(document, dict):
            value = document.get("output_contract", document)
            if isinstance(value, dict):
                return value
    except json.JSONDecodeError:
        pass
    lines = task_text.splitlines()
    for index, line in enumerate(lines):
        if "output_contract" not in line.casefold():
            continue
        tail = "\n".join(lines[index + 1:])
        match = re.search(r"```(?:json)?\s*\n(.*?)```", tail, flags=re.IGNORECASE | re.DOTALL)
        if match:
            try:
                value = json.loads(match.group(1))
            except json.JSONDecodeError as exc:
                raise PipelineError("output_contract contains invalid JSON: %s" % exc.msg)
            if isinstance(value, dict):
                return value.get("output_contract", value)
            raise PipelineError("output_contract JSON must be an object")
    return {}


def contract_required_fields(contract: Dict[str, Any]) -> List[str]:
    required = list(RESULT_FIELDS)
    for key in ("required_result_fields", "required_fields"):
        value = contract.get(key, [])
        if isinstance(value, list):
            required.extend(item for item in value if isinstance(item, str))
    fields = contract.get("fields")
    if isinstance(fields, list):
        required.extend(item if isinstance(item, str) else item.get("name") for item in fields
                        if isinstance(item, str) or (isinstance(item, dict) and isinstance(item.get("name"), str)))
    elif isinstance(fields, dict):
        required.extend(fields.keys())
    return sorted(set(required))


def clean_generated_files(directory: Path, suffix: str = ".json") -> None:
    """Remove only regular generated files directly inside a pipeline directory."""
    if not directory.exists():
        return
    for path in directory.iterdir():
        if path.is_file() and not path.is_symlink() and path.suffix == suffix:
            path.unlink()


def make_batches(stage: str, paragraphs: Sequence[Dict[str, Any]], max_chars: int = 4500,
                 max_batches: int = 20) -> List[Dict[str, Any]]:
    """Adaptive character-bounded batches; paragraphs are never split."""
    if max_chars < 500:
        raise PipelineError("Batch character limit must be at least 500")
    batches: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    size = 0
    for paragraph in paragraphs:
        item = {
            "source_id": paragraph["source_id"],
            "paragraph_id": paragraph["paragraph_id"],
            "text": paragraph["text"],
        }
        item_size = len(item["text"]) + len(item["source_id"]) + len(item["paragraph_id"]) + 80
        if current and size + item_size > max_chars:
            batches.append(current)
            current, size = [], 0
        current.append(item)
        size += item_size
    if current:
        batches.append(current)
    if len(batches) > max_batches:
        # Deterministically consolidate into at most max_batches groups.  Oversize
        # character batches are reported rather than silently dropping evidence.
        groups: List[List[Dict[str, Any]]] = [[] for _ in range(max_batches)]
        for index, paragraph in enumerate(paragraphs):
            groups[min(max_batches - 1, index * max_batches // max(1, len(paragraphs)))].append({
                "source_id": paragraph["source_id"], "paragraph_id": paragraph["paragraph_id"],
                "text": paragraph["text"],
            })
        batches = [group for group in groups if group]
    result = []
    for index, items in enumerate(batches, 1):
        result.append({
            "batch_id": "%s-B%03d" % (stage, index),
            "stage": stage,
            "character_count": sum(len(item["text"]) for item in items),
            "character_limit": max_chars,
            "items": items,
        })
    return result


def sentence_spans(text: str) -> List[Tuple[int, int, str]]:
    spans = []
    start = 0
    for match in re.finditer(r"(?<=[.!?])(?:\s+|$)", text):
        end = match.start() + 1
        sentence = text[start:end].strip()
        if sentence:
            leading = len(text[start:end]) - len(text[start:end].lstrip())
            spans.append((start + leading, end, sentence))
        start = match.end()
    if start < len(text):
        sentence = text[start:].strip()
        if sentence:
            leading = len(text[start:]) - len(text[start:].lstrip())
            spans.append((start + leading, len(text), sentence))
    return spans


def response_payload(path: Path) -> Any:
    """Read a model response and turn JSON errors into batch-validation errors."""
    try:
        return read_json(path)
    except PipelineError:
        raise


def extract_records(payload: Any, key: str) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict) and isinstance(payload.get(key), list):
        records = payload[key]
    else:
        raise PipelineError("Response must be a list or an object containing %s list" % key)
    if not all(isinstance(item, dict) for item in records):
        raise PipelineError("Every %s response record must be an object" % key)
    return records


def schema_validate(instance: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """Small JSON-Schema subset validator used to avoid external dependencies.

    Supports the constructs used by this skill: type, required, properties,
    items, enum, pattern, minItems, minLength and additionalProperties=false.
    """
    errors: List[str] = []
    expected = schema.get("type")
    types = {
        "object": dict, "array": list, "string": str, "boolean": bool,
        "null": type(None), "number": (int, float), "integer": int,
    }
    if expected:
        expected_list = expected if isinstance(expected, list) else [expected]
        valid = False
        for name in expected_list:
            python_type = types.get(name)
            if python_type and isinstance(instance, python_type):
                if name in ("number", "integer") and isinstance(instance, bool):
                    continue
                valid = True
                break
        if not valid:
            return ["%s: expected type %s" % (path, expected)]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append("%s: value %r is not in enum %r" % (path, instance, schema["enum"]))
    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append("%s: string does not match %s" % (path, schema["pattern"]))
        if len(instance) < schema.get("minLength", 0):
            errors.append("%s: string is shorter than minLength" % path)
    if isinstance(instance, list):
        if len(instance) < schema.get("minItems", 0):
            errors.append("%s: array has fewer than minItems" % path)
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(instance):
                errors.extend(schema_validate(item, schema["items"], "%s[%d]" % (path, index)))
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append("%s: required property %s is missing" % (path, key))
        properties = schema.get("properties", {})
        for key, value in instance.items():
            if key in properties:
                errors.extend(schema_validate(value, properties[key], path + "." + key))
            elif schema.get("additionalProperties") is False:
                errors.append("%s: additional property %s is not allowed" % (path, key))
    return errors


def graph_node(graph: Dict[str, Any], node_id: str) -> Optional[Dict[str, Any]]:
    for node in graph.get("nodes", []):
        if node.get("node_id") == node_id:
            return node
    return None


def public_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """Add the task's flat evidence fields while retaining query compatibility."""
    item = dict(node)
    node_id = item.get("node_id", item.get("entity_id", ""))
    occurrences = item.get("occurrences", item.get("evidence", []))
    first = occurrences[0] if occurrences else {}
    item.update({
        "node_id": node_id,
        "entity_id": node_id,
        "type": item.get("entity_type", item.get("type")),
        "surface_form": item.get("surface_form", first.get("surface", item.get("canonical_name", ""))),
        "normalized_name": item.get("normalized_name", item.get("canonical_name", "")),
        "source_id": first.get("source_id"),
        "paragraph_id": first.get("paragraph_id"),
        "quote": first.get("quote"),
        "evidence": occurrences,
        "occurrences": occurrences,
    })
    return item


def graphml_text(graph: Dict[str, Any]) -> str:
    """Serialize a deterministic, XML-parseable GraphML document."""
    ns = "http://graphml.graphdrawing.org/xmlns"
    ET.register_namespace("", ns)
    root = ET.Element("{%s}graphml" % ns)
    keys = [
        ("node_name", "node", "canonical_name"), ("node_type", "node", "entity_type"),
        ("node_aliases", "node", "aliases_json"), ("node_sources", "node", "source_ids_json"),
        ("edge_type", "edge", "type"), ("edge_direction", "edge", "direction"),
        ("edge_condition", "edge", "condition"), ("edge_outcome", "edge", "outcome"),
        ("edge_quote", "edge", "quote"), ("edge_strength", "edge", "evidence_strength"),
        ("edge_evidence", "edge", "evidence_json"),
    ]
    for key_id, kind, attr in keys:
        ET.SubElement(root, "{%s}key" % ns, {
            "id": key_id, "for": kind, "attr.name": attr, "attr.type": "string",
        })
    graph_element = ET.SubElement(root, "{%s}graph" % ns, {
        "id": "evidence_graph", "edgedefault": "directed",
    })
    for node in graph.get("nodes", []):
        element = ET.SubElement(graph_element, "{%s}node" % ns, {"id": node["node_id"]})
        values = {
            "node_name": node.get("canonical_name", ""),
            "node_type": node.get("entity_type", ""),
            "node_aliases": json.dumps(node.get("aliases", []), ensure_ascii=False, sort_keys=True),
            "node_sources": json.dumps(node.get("source_ids", []), sort_keys=True),
        }
        for key_id, value in values.items():
            data = ET.SubElement(element, "{%s}data" % ns, {"key": key_id})
            data.text = str(value)
    for edge in graph.get("edges", []):
        attributes = {"id": edge["edge_id"], "source": edge["from"], "target": edge["to"]}
        if edge.get("direction") == "undirected":
            attributes["directed"] = "false"
        element = ET.SubElement(graph_element, "{%s}edge" % ns, attributes)
        values = {
            "edge_type": edge.get("type", ""), "edge_direction": edge.get("direction", ""),
            "edge_condition": edge.get("condition") or "", "edge_outcome": edge.get("outcome") or "",
            "edge_quote": edge.get("quote") or "", "edge_strength": edge.get("evidence_strength", ""),
            "edge_evidence": json.dumps(edge.get("evidence", []), ensure_ascii=False, sort_keys=True),
        }
        for key_id, value in values.items():
            data = ET.SubElement(element, "{%s}data" % ns, {"key": key_id})
            data.text = str(value)
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def graph_markdown(graph: Dict[str, Any]) -> str:
    lines = [
        "# Evidence graph: %s" % graph.get("case_id"), "",
        "Synthetic example: %s" % str(bool(graph.get("synthetic"))).lower(),
        "Status: %s" % graph.get("metadata", {}).get("status", "unknown"), "",
        "## Nodes", "",
    ]
    for node in graph.get("nodes", []):
        lines.append("- **%s** `%s` (%s); sources: %s; aliases: %s" % (
            node.get("canonical_name"), node.get("node_id"), node.get("entity_type"),
            ", ".join(node.get("source_ids", [])) or "none",
            ", ".join(node.get("aliases", [])) or "none",
        ))
        for evidence in node.get("occurrences", []):
            lines.append("  - %s / %s: “%s”" % (
                evidence.get("source_id"), evidence.get("paragraph_id"), evidence.get("quote")))
    lines.extend(["", "## Edges", ""])
    for edge in graph.get("edges", []):
        lines.append("- `%s` **%s** `%s` → `%s`; condition: %s; outcome: %s" % (
            edge.get("edge_id"), edge.get("type"), edge.get("from"), edge.get("to"),
            edge.get("condition") or "not stated", edge.get("outcome") or "not stated",
        ))
        for evidence in edge.get("evidence", []):
            lines.append("  - %s / %s: “%s”" % (
                evidence.get("source_id"), evidence.get("paragraph_id"), evidence.get("quote")))
    lines.extend(["", "## Alignment and merge log", ""])
    if not graph.get("merge_log"):
        lines.append("- No merge or kept-separate decisions were recorded.")
    for record in graph.get("merge_log", []):
        lines.append("- `%s` %s `%s`; basis: %s / %s; reason: %s" % (
            record.get("kept_id"), record.get("decision"), ", ".join(record.get("merged_ids", [])),
            record.get("basis_source_id"), record.get("basis_paragraph"), record.get("reason"),
        ))
    lines.extend(["", "## Conflicts", ""])
    conflicts = graph.get("conflicts", [])
    if not conflicts:
        lines.append("- None detected; absence of detection is not absence of conflict.")
    for conflict in conflicts:
        lines.append("- `%s`: %s (not adjudicated)" % (
            conflict.get("conflict_id", "conflict"), conflict.get("reason", "conflicting evidence")))
    lines.append("")
    return "\n".join(lines)


def print_json(value: Any) -> None:
    sys.stdout.write(json_text(value))
