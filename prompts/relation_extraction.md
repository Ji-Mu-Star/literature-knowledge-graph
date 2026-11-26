# Relation extraction prompt

Extract supported relations from one supplied batch and its aligned node catalog. Return one strict JSON object and no Markdown or commentary.

```json
{
  "edges": [
    {
      "type": "uses | compares | outperforms | supports | contradicts | measures | achieves | same_concept",
      "from": "existing E node_id",
      "to": "existing E node_id",
      "direction": "directed",
      "condition": null,
      "outcome": null,
      "source_id": "single source containing the evidence",
      "paragraph_id": "JATS paragraph_id",
      "quote": "short exact paragraph substring that explicitly states the relation",
      "evidence_strength": "direct | qualified | reported",
      "attribution": "author_claim | cited_claim | unknown",
      "evidence": [
        {"source_id": "same source", "paragraph_id": "same paragraph", "quote": "same exact quote"}
      ]
    }
  ]
}
```

Rules:

1. A relation requires an explicit textual statement; co-occurrence, similarity, and speculation do not establish an edge.
2. Preserve the stated direction. Fill `condition` and `outcome` only with exact substrings of `quote`; otherwise use `null`. Never combine a condition, sample, or numerical result from different papers.
3. Ordinary edges must use evidence from one paper, and both endpoint nodes must have an occurrence in that source. A review's report of another result uses `reported`, not `direct`.
4. `same_concept` is an undirected cross-paper soft link, not an identity merge. It requires exactly two evidence records from different sources. Do not create any other cross-paper edge.
5. Keep competing claims as separate edges. Do not decide which paper is correct and do not merge numerical outcomes.
6. If no relation is explicit, return `{"edges":[]}`. A retry request identifies validation errors; only one retry is permitted.
