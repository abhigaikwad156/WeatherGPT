# WeatherGPT chatbot performance audit

## Scope and evidence

This audit traces `POST /api/v1/conversations/messages` through
`backend/app/services/conversations.py`, the agricultural pipeline, Gemini REST
integration, pgvector retrieval, weather tools, and `frontend/src/pages/ChatPage.tsx`.
It also checks application startup, database configuration, existing migrations,
Redis use, and the current backend test suite.

An initial baseline test run exposed two issues: the local `.env` overrides the
RAG threshold expected by one test, and a Gemini test asserted outdated prompt
wording. The stale assertion was corrected; the local `.env` was left unchanged.
The final backend suite passes when run with `RAG_MINIMUM_SCORE=0.4` in the test
process.

## Request-to-response path

1. FastAPI authenticates the request and provides a synchronous SQLAlchemy
   session. The synchronous route is run in FastAPI's worker thread pool; it
   does not block the event loop.
2. `handle_message` loads/creates the conversation, persists the user message,
   and detects intent.
3. Agricultural questions build a retrieval service, then the pipeline reads
   farm context, lists crops, reads matching farm context again, and reads
   weather history/forecasts before deterministic rules and (where applicable)
   pgvector retrieval.
4. `WeatherTool.run` is invoked even when the intent does not need weather; its
   initial farm lookup therefore also runs for general questions and agricultural
   questions already handled by the agricultural pipeline.
5. The chat makes at most one `GeminiChatService.respond` generation call. The
   deterministic irrigation answer bypasses Gemini. Farm-planner and crop-health
   endpoints use the same Gemini adapter but are separate flows.
6. Gemini REST `generateContent` runs synchronously and retries selected
   transient errors. Its HTTP client is reused by the application lifespan, but
   has a 60-second timeout; the retry backoff has no jitter.
7. The assistant message is stored and committed only after generation completes.
   The frontend awaits the complete JSON response and then renders the answer.

## Severity-ranked bottlenecks

| Severity | Finding | Verified evidence and impact |
| --- | --- | --- |
| **High** | No token streaming | The chat route waits for `respond()` and returns JSON; the React client calls `response.json()`. Time-to-first-visible-token is therefore at least full Gemini generation time. |
| **High** | Unnecessary database reads | The agricultural path reads farm context twice and lists crops once. `WeatherTool.run()` also loads a farm for every intent, including greetings/general questions and many agricultural questions. This adds database round trips without helping those answers. |
| **High** | Generous Gemini timeout/retry budget | Chat uses a 60-second HTTP timeout and retries transient statuses/transport errors up to the configured retry count. This increases worst-case latency and ties up a worker. |
| **Medium** | Remote query embedding on each RAG request | Semantic retrieval makes a synchronous embedding HTTP request for each uncached query. Only duplicate retrievals within a single message request are memoized; there is no cross-request embedding cache. |
| **Medium** | Stage-level visibility is incomplete | Gemini and embedding attempts log duration, but request total, intent, RAG/database/weather stages, TTFT, token usage, LLM calls/request, percentiles, and cache-hit rate are not tracked as a unified set. |
| **Medium** | Prompt/output budget is large | A lengthy safety/system instruction is sent for each request and chat generation allows 4,096 output tokens. The output limit can be tightened for chat, but prompt safety and grounded evidence must remain intact. |
| **Low** | Query path checks and cache lifecycle | The vector repository already uses a pooled SQLAlchemy engine and the chat/embedding HTTP clients are application-scoped. However, weather cache/provider construction happens in the request path; the existing Redis weather cache creates separate Redis clients (and Upstash clients) rather than sharing an app-scoped connection pool. |
| **Low** | Conversation history is not loaded | Conversations persist messages, but the chat generation prompt contains only the current question and verified context. History is not an existing capability to preserve; adding it needs a separate bounded-context behavior decision and can increase token cost. |

## Existing optimizations and constraints

- PostgreSQL connections are pooled by one module-level SQLAlchemy engine.
- Gemini and embedding HTTPX clients are created at application startup and
  closed at shutdown for chat requests.
- RAG has a per-request retrieval memoizer, configurable minimum similarity
  score, metadata filters, source attribution, and an existing IVFFlat cosine
  index. No corpus-size or query-plan evidence justifies changing the index or
  reducing `top-k`.
- Weather responses already have a Redis/Upstash cache with TTL and stale-data
  handling. It must remain farm/location-specific and must not be replaced by
  generated-answer caching.
- A shared request limiter already uses Redis and degrades to process-local
  limiting when Redis is unavailable.
- RAG and Gemini calls are synchronous inside the synchronous FastAPI route;
  moving this route to `async def` without moving the I/O would make event-loop
  blocking worse.

## Original proposed implementation

1. Add a separate authenticated fetch-based SSE endpoint, retaining the existing
   JSON endpoint. Stream Gemini output, handle client disconnects, and persist
   the final assistant message only after successful completion.
2. Let the React chat consume the SSE endpoint and append partial assistant
   output while preserving existing cards, citations, errors, and conversation
   IDs. Keep a safe fallback to the existing JSON contract if streaming is not
   available.
3. Avoid invoking weather lookup for intents that do not need it. Reuse the
   farmer context already loaded by the agricultural flow and avoid repeated
   farm/profile reads when this can be done without sharing a SQLAlchemy session
   across concurrent work.
4. Add privacy-safe structured stage timing and Gemini usage/call counters.
   Measure total request time and streamed TTFT; do not log prompts, answers,
   farm identifiers, or credentials.
5. Reuse existing application-scoped clients and pools. Add only bounded,
   correctly scoped caching if its invalidation and failure behavior are
   testable; do not cache full recommendations or source retrieval against an
   unversioned corpus.
6. Add focused tests for stream protocol, disconnect/stream errors, preserved
   JSON behavior, skipped irrelevant weather lookups, telemetry safety, and
   cache behavior where implemented.

## Implemented changes and verification

- Added authenticated `POST /api/v1/conversations/messages/stream`. It streams
  Gemini deltas, emits completion/error events, handles client disconnects, and
  commits the assistant response only after successful generation. The existing
  JSON endpoint remains available.
- Updated the React chat to render streamed text incrementally, consume final
  response metadata, and fall back to the JSON endpoint when an older backend
  responds with 404/405.
- Avoided weather lookups for unknown/general intent and reused joined farmer
  context to remove repeated farm/profile reads in the agricultural tool.
- Added hashed Redis query-embedding caching scoped by provider, model,
  dimension, and task type. Cache failures fall back to the embedding provider;
  retrieved documents and recommendations are not cached.
- Kept retrieval top-k configurable with the existing default of five, removed
  exact duplicate excerpts while retaining source citations, and preserved the
  existing similarity threshold and pgvector index.
- Reused application-lifetime Gemini, embedding, weather, and Redis clients for
  the chat path. Added Gemini timeouts and bounded retries with jitter before
  any stream content is emitted; retries stop after partial output.
- Added privacy-conscious request/stage/database/Gemini timing and usage logs,
  plus bounded process-local p50/p95 and cache-hit summaries. Logs exclude
  prompts, answers, farm identifiers, SQL text, and credentials.

Verification completed:

- Backend: `RAG_MINIMUM_SCORE=0.4 python -m pytest backend\tests -q` — passed.
- Backend lint: Ruff check on changed Python files — passed.
- Frontend: `npm run test` — 12 test files and 60 tests passed.
- Frontend: `npm run build` — TypeScript check and Vite production build passed.
  Vite reports the existing warning for a minified chunk over 500 kB.
- `git diff --check` — passed.
- Added coverage for SSE behavior and concurrent stream requests, embedding
  cache hit/miss/failure paths, Gemini streaming/retries, and frontend stream
  rendering/fallback behavior.

Frontend lint was not verified: the installed `typescript-eslint` rejects the
installed TypeScript 7.0.2 version. This is a tooling compatibility issue, not
a lint result.

## Modified files

- Configuration: `.env.example`
- Backend: `backend/app/api/v1/routes/conversations.py`,
  `backend/app/conversation/agricultural_pipeline.py`,
  `backend/app/conversation/agricultural_tools.py`,
  `backend/app/conversation/gemini.py`,
  `backend/app/conversation/weather_tool.py`,
  `backend/app/core/config.py`, `backend/app/core/metrics.py`,
  `backend/app/infrastructure/database.py`, `backend/app/main.py`,
  `backend/app/rag/embeddings.py`, `backend/app/rag/postgres.py`,
  `backend/app/rag/retrieval.py`, `backend/app/services/conversations.py`,
  `backend/app/weather/cache.py`, `backend/app/weather/factory.py`
- Tests: `backend/tests/integration/test_conversation_stream.py`,
  `backend/tests/unit/test_agricultural_pipeline.py`,
  `backend/tests/unit/test_gemini.py`, `backend/tests/unit/test_rag.py`
- Frontend: `frontend/src/api/client.test.ts`,
  `frontend/src/api/client.ts`, `frontend/src/api/weatherGpt.ts`,
  `frontend/src/pages/ChatPage.test.tsx`,
  `frontend/src/pages/ChatPage.tsx`
- Documentation: `docs/RAG.md`, `docs/CHATBOT_PERFORMANCE_AUDIT.md`

## Benchmark limits and deployment

No before/after end-to-end latency is claimed from source inspection or unit
tests. A meaningful benchmark requires the same deployed database, Redis,
Gemini model/key, representative question set, and warm/cold cache conditions.
The local baseline test suite uses mocked provider traffic and cannot measure
real Gemini TTFT or production p50/p95. The performance targets of 1–2 seconds
for simple requests, 2–4 seconds for RAG, and 3–6 seconds for weather + RAG are
not verified. Capture those metrics in staging before and after deployment
using the added instrumentation. Percentiles are process-local, so aggregate
across Render workers externally if deployment-wide percentiles are required.

Deployment requires no database migration. Configure the optional
`GEMINI_TIMEOUT_SECONDS`, `RAG_EMBEDDING_CACHE_TTL_SECONDS`, and
`RAG_RETRIEVAL_TOP_K` settings as needed; defaults are documented in
`.env.example`. Deploy the backend and frontend together, verify the authenticated
SSE route through the production proxy (including that it forwards event-stream
responses without buffering), and confirm the existing JSON endpoint still
works. Then compare staged p50/p95 latency, cache hit rate, Gemini calls/tokens,
and time-to-first-token under equivalent traffic and cache conditions.

Remaining considerations: provider/network/database latency still dominates
cache misses; process-local percentile summaries are not fleet-wide metrics;
the frontend bundle warning remains; and no answer or retrieval cache was
introduced because agricultural and corpus freshness do not yet have a safe
invalidation contract.
