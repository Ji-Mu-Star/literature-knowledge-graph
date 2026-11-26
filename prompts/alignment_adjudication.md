# Difficult alignment adjudication prompt

Review only the supplied candidates in `alignment_candidates.json`. Return strict JSON with no commentary. The default for every unresolved candidate is `kept_separate`.

```json
{
  "decisions": [
    {
      "candidate_id": "A0001",
      "decision": "merge | kept_separate",
      "validated": true,
      "reason": "specific identity evidence or reason for separation",
      "evidence": [
        {"source_id": "first source", "paragraph_id": "P1", "quote": "exact first-source substring"},
        {"source_id": "second source", "paragraph_id": "P2", "quote": "exact second-source substring"}
      ]
    }
  ]
}
```

Rules:

1. Merge only when the two mentions denote the same entity, supported by a shared explicit identifier or equivalent defining evidence. Matching names, abbreviations, methods, materials, or tasks are insufficient.
2. A validated cross-source merge requires `validated:true`, a reason, and exactly two verbatim evidence records covering both sources. The script rejects unsupported merges.
3. Use `kept_separate` for ambiguous identity, homonyms, distinct physical samples, distinct model instances, datasets, or experimental conditions. For these decisions, `validated` and `evidence` may be omitted.
4. A `same_concept` soft link is generated separately; it does not assert instance identity.
5. Do not adjudicate candidates not supplied in the file. Use at most six model calls for all alignment decisions.
