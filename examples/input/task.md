# SYNTHETIC EXAMPLE evidence-graph task

This task concerns only fabricated demonstration text. It must not be described as a real literature review. Build a source-scoped evidence graph, retain verbatim JATS paragraph quotes, and compare common concepts without merging cross-paper instances merely because their names match.

## output_contract

```json
{
  "required_result_fields": [
    "case_id",
    "status",
    "status_reason",
    "answer",
    "graph_files",
    "queries",
    "evidence",
    "uncertainty",
    "merge_log",
    "conflicts",
    "change_record",
    "provenance",
    "run_info"
  ],
  "required_non_null": [
    "case_id",
    "answer",
    "graph_files",
    "queries",
    "evidence",
    "provenance",
    "run_info"
  ],
  "query_requirements": {
    "minimum_successful": 3,
    "minimum_no_result": 1
  },
  "answer_scope": "Graph-derived synthetic demonstration only; juxtapose source conditions and outcomes without adjudication."
}
```
