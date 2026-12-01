# RAG knowledge engine

## Document formats

**Structured** (one or more issues per file, separated by a new `ISSUE_ID:` or `---`):

```text
ISSUE_ID: KB-1042
TITLE: Display controller timeout (E-1042)
CATEGORY: hardware
PRODUCT: DCX-220 Display Controller
ERROR_CODE: E-1042            (comma separated; N/A allowed)
SYMPTOMS: ...                 (multi-line values continue until the next KEY:)
POSSIBLE_CAUSES: ...
RESOLUTION: ...
VERIFICATION: ...
LAST_UPDATED: 2026-09-14
```

**Free-form**: any text; sections are split on Markdown headings, ALL-CAPS lines and underlined
headings. Error codes are extracted with a configurable pattern (`ERROR_CODE_PATTERN`,
`ERROR_CODE_EXCLUDED_PREFIXES` exclude ids such as `DEV-`, `SITE-`, `KB-` and product models).

## Ingestion pipeline

1. Upload validation: `.txt` only, ≤ `MAX_UPLOAD_BYTES` (5 MB), ≤ 20 files per request, UTF-8/UTF-16,
   no NUL bytes, ≥ 95 % printable; filenames sanitised.
2. **Duplicate detection**: SHA-256 of the content against every current version → `duplicate`.
3. **Versioning**: same filename → new version; older versions remain stored but inactive.
4. Instruction-like text is detected and recorded (`meta.injection_flags`); content is neutralised
   when shown to the model.
5. Celery `index_document_task`: parse → issue rows → **issue-aware chunks** → embeddings → activate
   the version atomically (previous chunks/issues `is_current=false`). Retries ×3, then `failed`.
6. Delete: soft-deletes the document, removes chunks/issues/embeddings and archived files.

### Issue-aware chunking

An issue is kept as **one chunk** when ≤ 3,500 characters, so symptoms, causes, resolution and
verification stay together. Longer issues become an *overview* chunk (symptoms + causes) and one or
more *resolution* chunks; **every chunk repeats the issue header** (id, title, error codes) and
resolution chunks include a symptom summary, so the relationship is never lost.

## Embeddings

* Default: **BAAI/bge-m3** (1024-d, normalised) via Sentence Transformers on CPU (`INSTALL_ML=true`).
* Alternatives: any Sentence Transformers model — set `EMBEDDING_MODEL` and `EMBEDDING_DIMENSION`
  (known models are validated: e.g. bge-small 384, bge-base 768, e5-large 1024).
* `hash` provider: deterministic hashed n-grams for development/tests (rejected in production).
* The model is registered in `embedding_models` (provider, name, dimension); a dimension mismatch
  fails fast. After switching models run **Knowledge base → Reindex all** (or
  `POST /knowledge/reindex-all`); embeddings for the new model are stored alongside the old ones and
  only the active model is queried.

## Hybrid retrieval

```
query ─┬─ vector search  (HNSW, cosine, active model + dimension only)
       ├─ full-text      (to_tsquery OR of informative terms, ts_rank_cd)
       └─ exact error-code match (GIN on error_codes, weight ×2)
             └─ metadata filters (category, product, error code, document) on every retriever
                      ↓
           reciprocal rank fusion (k = 60) → optional cross-encoder rerank (bge-reranker-v2-m3)
                      ↓
           relevance gate → top-k → retrieval_logs
```

### Relevance gate

A chunk may be **cited** only if one of:

* the query contains error codes and the chunk carries one of them;
* keyword coverage of the query's informative terms ≥ 50 % (≥ 60 % when the query has an
  undocumented error code);
* cosine similarity ≥ the model threshold (`RAG_MIN_SIMILARITY`, default 0.55 for Sentence
  Transformers, 0.60 for the hash mock).

The agent's knowledge tool uses `relevant_only=True`; the retrieval-testing UI shows every result
with its relevance verdict, signals (rank per retriever), similarity and coverage.

## Answers & citations

* Sources are numbered `[S1]…` and returned with filename, version, issue and section.
* The validator removes citations that do not exist, appends a source list when the model forgot to
  cite, and adds a disclaimer if the model claims a documented procedure without any source.
* With no relevant source the assistant states that no documented resolution exists and labels
  any advice "General suggestion (not from PMIJ documentation)".
