# Agricultural Retrieval-Augmented Generation

## Purpose

WeatherGPT's agricultural knowledge layer retrieves guidance from explicitly trusted
documents before any LLM explanation. Its operator-only ingestion CLI fetches documents
only from an exact HTTPS host allowlist; it does not browse arbitrary pages or treat
random online content as authoritative. A separate discovery workflow inspects configured
institutional index pages and writes untrusted candidates for review; discovery never
approves or ingests documents.

Supported document categories include crop cultivation guides, government advisories,
weather guidance, disaster preparedness, irrigation guidance, and spraying guidance.

## Pipeline

`Document -> extraction -> chunking -> metadata -> embeddings -> vector storage -> retrieval -> context filtering -> LLM`

The implementation is in [`backend/app/rag/`](../backend/app/rag/):

1. `extract.py` accepts UTF-8 plain text, HTML, and text-based PDFs using local extraction.
   It performs no network access and rejects empty/scanned PDFs without extractable text.
2. `chunking.py` creates deterministic overlapping chunks.
3. `types.py` carries source metadata on every document and chunk.
4. `embeddings.py` defines the embedding-provider contract. `GeminiEmbeddingProvider`
   uses `GEMINI_API_KEY` and `RAG_EMBEDDING_MODEL` for semantic query and document
   embeddings. `AlibabaEmbeddingProvider` uses Alibaba Cloud Model Studio's
   OpenAI-compatible `/embeddings` API, `DASHSCOPE_API_KEY`, and `text-embedding-v4`.
   Select it with `EMBEDDING_PROVIDER=alibaba` and configure the workspace/region API
   endpoint in `DASHSCOPE_BASE_URL`. `CohereEmbeddingProvider` uses Cohere's `/v2/embed`
   API, `COHERE_API_KEY`, and the `embed-v4.0` model. Set
   `EMBEDDING_PROVIDER=cohere` to select it; it uses `search_document` during ingestion
   and `search_query` for questions. Ingestion and query paths use the same provider factory.
   The pgvector migration is fixed at 1536 dimensions, so `RAG_EMBEDDING_DIMENSION`
   must remain 1536. `HashEmbeddingProvider` is only
   deterministic test scaffolding. Document ingestion uses each provider's batch API and
   preserves source chunk order; query embeddings use the same selected provider and model.
   When Redis is configured, exact query embeddings are cached for
   `RAG_EMBEDDING_CACHE_TTL_SECONDS` (default 86,400). Cache keys are hashed and include
   the provider, model, dimension, and task type. A Redis failure falls back to the
   configured embedding provider. Retrieved documents and generated advice are not cached.
   Gemini HTTP 429 responses honor the retry delay and activate a process-wide cooldown for
   that model/key combination.
5. `postgres.py` stores embeddings in PostgreSQL `pgvector` and filters metadata in SQL.
6. `retrieval.py` applies query embedding, metadata filters, score thresholds, and emits
   source-bearing context for an LLM. The default retrieval count remains five chunks and
   can be configured with `RAG_RETRIEVAL_TOP_K` (1–20); the relevance threshold remains
   independently calibrated.

## Trusted-source policy

Ingestion requires both `metadata.trusted == true` and an exact publisher match in
`RAG_TRUSTED_PUBLISHERS`. URL ingestion additionally requires an exact host match in
`RAG_TRUSTED_DOMAINS`, HTTPS on port 443, public DNS results, safe redirects, a supported
PDF/HTML content type and format, and a response within `RAG_WEB_MAX_DOWNLOAD_BYTES`.
Redirects are revalidated before the next request. The downloader does not use ambient
proxy settings. Operators must supply the publisher, title, publication date, language,
document type, and source identifier; the original URL is retained as provenance. Content
SHA-256 is kept in existing chunk metadata so identical content is not ingested again under
another URL.

## PostgreSQL and pgvector

Migration `20260910_0005_agricultural_rag.py` enables the PostgreSQL `vector` extension
and creates `agricultural_document_chunks` with a `vector(1536)` embedding column and an
IVFFlat cosine index. The production embedding model must therefore emit 1536 dimensions,
or the migration and model configuration must be changed together. Apply migrations only
on PostgreSQL instances where the pgvector extension is installed and permitted.

The in-memory repository is used for unit tests and local logic verification. It is not a
replacement for production vector storage.

Each chunk records its embedding provider and model in its existing JSON metadata. Vector
search filters on both fields, so switching to Alibaba does not compare Alibaba query
vectors against old Gemini vectors. Existing Gemini rows are not changed or deleted and
continue to be searchable when Gemini is selected. Re-ingest documents to create vectors
for the selected provider; re-ingestion replaces the existing chunks for that document.
Do not run two embedding-provider configurations against the same collection concurrently.

## Local setup and ingestion

Configure `GEMINI_API_KEY` and an exact JSON list of approved publishers in
`RAG_TRUSTED_PUBLISHERS`, for example `RAG_TRUSTED_PUBLISHERS=["Agriculture Department"]`.
For Alibaba embeddings, set `EMBEDDING_PROVIDER=alibaba`, `DASHSCOPE_API_KEY`, and
`DASHSCOPE_BASE_URL` to the compatible endpoint for the workspace and region. For Cohere,
set `EMBEDDING_PROVIDER=cohere` and `COHERE_API_KEY`. No SDK dependency is required.
Set `RAG_MINIMUM_SCORE` after evaluating a small set of representative query/document
pairs; production startup rejects the development default of zero. The score is cosine
similarity and should be calibrated against the chosen embedding model and corpus.

From the `backend/` directory, run the operator-only CLI against a local UTF-8 `.txt`,
`.html`, or text-based `.pdf` file, or an allowlisted HTTPS PDF/HTML URL:

```powershell
python -m app.rag.ingest_cli .\approved\irrigation-guide.txt `
   --source-id guide-2026-01 `
   --title "Reviewed irrigation guide" `
   --publisher "Agriculture Department" `
   --document-type irrigation `
   --language en `
   --publication-date 2026-01-15 `
   --source-uri https://example.org/guide
```

For URL ingestion, use the URL as the positional source instead of a local path; the CLI
records it as `source_uri`. The publisher must exactly match the configured allowlist.
The CLI emits a JSON status with extracted-text length, chunk count, embedding count, and
storage result. A repeated URL source ID is skipped without replacing existing chunks.
Reusing a source ID with a local file retains the previous replacement behavior. Ingestion
and query paths use the same embedding model configuration.

## Automated document discovery

Discovery is limited to the exact domains in `RAG_TRUSTED_DOMAINS`. Defaults include ICAR,
TNAU, MPKV, the India Meteorological Department's `mausam.imd.gov.in` and `imdagrimet.gov.in`,
the Maharashtra Agriculture Department's `krishi.maharashtra.gov.in`, Vasantdada Sugar
Institute's `vsisugar.com`, ICAR-Sugarcane Breeding Institute's `sugarcane.res.in`, and
ICAR-NBAIR's `databases.nbair.res.in`. Add other domains only after verifying and explicitly
allowlisting them. Publisher names remain a separate exact allowlist; a permitted domain
alone does not trust a publisher.

The configured indexes cover Vasantdada Sugar Institute (VSI) agronomy, soil, pests and
diseases; ICAR-Sugarcane Breeding Institute publications; ICAR-NBAIR's sugarcane database;
MPKV's agro-advisory page; IMD Agromet; Maharashtra Agriculture Department; and TNAU's
Sustainable Sugarcane Initiative. Known institutional domains map to exact publisher names,
but each candidate still requires `metadata_verified` and `approved` review. Scope hints
distinguish Maharashtra and Tamil Nadu institutions from national sources; they are not
regional-applicability claims. Confirm each document's applicability before labeling it
Maharashtra-specific.

Set `RAG_DISCOVERY_INDEX_URLS` to a JSON array of trusted HTML index pages (for example,
`["https://krishi.maharashtra.gov.in/","https://mausam.imd.gov.in/"]`). Prefer focused
institutional index pages for sugarcane cultivation, pests/diseases, irrigation, soil, or
agrometeorological advisories. Discovery checks direct PDF/HTML links, extracts text locally,
filters for sugarcane plus an agricultural topic, rejects invalid/empty/oversized files and
PDFs over 10 pages, and prioritizes smaller documents. It does not recursively crawl websites
or ingest the results. Dynamic PHP detail endpoints are not treated as documents.

From `backend/`, run discovery and write a review manifest:

```powershell
python -m app.rag.discovery_cli discover --manifest .\rag-discovery-candidates.json
```

Inspect each candidate's title, source URL, publication date (when present), publisher,
language, document type, and regional applicability. Confirm these details from the source,
then fill the publisher and other missing fields, set `metadata_verified` and `approved` to
`true`, and set regional applicability only when the document supports it. A blank publication
date is allowed when the source provides none. Do not label a source Maharashtra-specific
unless its contents establish that applicability. The review gate also requires an exact
publisher allowlist match, a verified region, the discovered content hash, and a trusted
HTTPS host.

Ingest only those reviewed entries:

```powershell
python -m app.rag.discovery_cli ingest --manifest .\rag-discovery-candidates.json
```

For an explicitly authorized bulk import of unverified candidates, use
`--allow-unverified-candidates`. This bypasses approval, metadata-verification, region, and
pesticide-validity review gates only; the exact publisher/domain allowlists, safe downloader,
and discovered content-hash check still apply. Missing dates stay null, unknown regions are
stored as `Unknown`, and TNAU sources are labeled as Tamil Nadu guidance. Source metadata is
marked `unverified`. Pesticide-related source text remains available to retrieval; this
workflow does not verify whether pesticide recommendations are current, registered, or
appropriate. Treat retrieved chemical and treatment information as source material, not as
current application advice, and verify it against current authoritative guidance. No database
migration is needed.

`RAG_DISCOVERY_MAX_DOCUMENTS` (default 30), `RAG_DISCOVERY_MAX_DOCUMENT_BYTES` (default
5 MiB), and `RAG_DISCOVERY_MAX_INDEX_PAGES` bound each run; the CLI accepts corresponding
`--max-documents`, `--max-document-bytes`, and `--max-index-pages` overrides for discovery.
Ingestion can be capped with `--max-documents`. The default SQLite sidecar
`.rag-ingestion-state.sqlite3` tracks statuses and errors, skips completed candidates on
rerun, and retries interrupted/failed work. It is not a production schema migration. If the
downloaded content differs from the reviewed content hash, ingestion is rejected and the
candidate must be rediscovered and reviewed again. Citations keep the reviewed title,
publisher, source URL, optional date, language, document type, and regional applicability.
Discovery flags pesticide/chemical-related content; the review manifest must explicitly
record current validity verification before such a candidate can be approved for ingestion.
This workflow cannot independently determine whether an older pesticide recommendation is
still registered or appropriate, so do not mark it verified without checking current
authoritative guidance. IMD district advisories are included only when directly linked and accessible through
configured trusted pages. The supplied `AGOperationalServicesToFarmers.php` endpoint returned
an authorization response during inspection; district-level advisories may need another
accessible public index to be discovered.

## LLM boundary

The retrieval service returns text plus source metadata. The conversational integration
passes filtered excerpts and source metadata to Gemini for knowledge-based claims and
requires citations. When no result clears `RAG_MINIMUM_SCORE`, the assistant must say
verified agricultural guidance was not found rather than inventing an answer.

The RAG layer does not make irrigation, spraying, sowing, or risk decisions. Those remain
in the deterministic Agricultural Decision Engine.
