# Entity extraction prompt

You are extracting entities from one supplied batch of paper paragraphs. The batch JSON is the only factual source. Return one strict JSON object and no Markdown or commentary.

```json
{
  "entities": [
    {
      "surface": "verbatim mention and substring of quote",
      "canonical_name": "surface form or explicitly supported alias expansion",
      "entity_type": "researcher | material | method | task | metric | conclusion",
      "aliases": ["only aliases explicit in the paragraph"],
      "source_id": "source_id supplied by the batch",
      "paragraph_id": "JATS paragraph_id supplied by the batch",
      "quote": "short exact contiguous substring of that paragraph",
      "attribution": "author_claim | cited_claim | unknown",
      "evidence_strength": "direct | qualified | reported",
      "identifiers": {"optional_scheme": "explicit identifier only"}
    }
  ]
}
```

Rules:

1. Extract only objects actually mentioned in the text. Do not add concepts from domain knowledge or from a file label.
2. Use `author_claim` for the paper authors' own claims, `cited_claim` for claims attributed to other work, and `unknown` when attribution cannot be determined. Use `reported` evidence strength for cited claims and `qualified` when the quote contains an explicit qualification.
3. Keep the surface form inside the quote exactly. Do not normalize whitespace, formulas, subscripts, capitalization, or punctuation inside either field.
4. Do not treat co-occurrence as an alias. Capture `full name (ABBR)` or `ABBR (full name)` only when explicitly printed.
5. One paragraph may yield zero entities. An empty `entities` list is valid. Do not invent an entity to fill a type.
6. Each response is validated by `extract.py`. If a retry request supplies errors, correct only the cited problems and return the same JSON shape. Only one retry is permitted.
