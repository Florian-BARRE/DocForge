# Configuration reference

Every DocForge service is configured through environment variables, loaded from per-service files
under `services/<service>/`. Each has a committed `.env.example` template — copy it to `.env` (which is
git-ignored) and adjust:

```bash
cp services/docforge/.env.example         services/docforge/.env
cp services/docforge/postgres.env.example  services/docforge/postgres.env
cp services/docforge/s3_config.json.example services/docforge/s3_config.json
cp services/bge_server/.env.example              services/bge_server/.env
cp services/mcp/.env.example                     services/mcp/.env   # only if you run the MCP server
```

> ⚠️ The template values are **local-dev defaults**. Change every password/secret/token before any
> deployment beyond your machine — see [deployment.md](deployment.md) and [PROD-HARDENING.md](PROD-HARDENING.md).

> **ML providers (embed / rerank / OCR / VLM / LLM) are NOT configured via env.** Their `base_url`, API
> key and model live **per collection** in the database (each collection's pipeline config). To use
> OpenAI / Mistral / Cohere / a local host, set it on the collection, not here.

### Albert API (per collection)

[Albert API](https://guides.ia.numerique.gouv.fr/albert-api) is OpenAI-compatible: its chat and vision
models run through the `openai_compatible` nodes, configured on the collection like any provider.

- **New collection**: the `albert` creation preset (`preset: "albert"`, « Albert API » in the wizard)
  turns figure enrichment and metadata generation on with Albert's endpoint and model aliases already
  set; fill the `api_key` of each hosted node in the Pipeline tab before ingesting. For Chunk metadata
  and Document metadata, the key is the stage's own **API key** field, next to its endpoint and model
  (the default every step of the stage's chain inherits); while it is empty the stage shows a notice.
  A collection created in 0.33.0 keeps its stored configuration: type the key there once.
- **Existing collection**: on each OpenAI-compatible node (vlm, figure_classify, the metagen prep nodes,
  the search query rewrite), set `base_url` to `https://albert.api.etalab.gouv.fr/v1`, the `api_key`
  and `model` to an alias: `openweight-medium` (chat and images), `openweight-small` (lighter, chat
  and images) or `openweight-large` (text only, the lowest request quota). An alias follows Albert when
  it moves to a newer model; a model id pins one.
- **Quotas**: add `quota: {"mode": "headers", "minute_token_limit": <your tier's TPM>}` to the vlm,
  llm, figure_classify and structgen nodes. Their calls then read Albert's `x-ratelimit-*` headers,
  wait in place for a short reset and park the job (`waiting`) until a long one, instead of failing
  it. `allowed_hours` restricts them to a daily window. The limits are per Albert account, shared by
  every key and application of the account; `WORKER_QUOTA_LEDGER_ENABLED` shares the budget between
  the workers.
- **Egress**: when `PROVIDER_EGRESS_ALLOWLIST` is set, add `albert.api.etalab.gouv.fr` to it.
- **Embeddings** stay on the collection's embedder: moving them to `openweight-embeddings` changes
  the vectors and needs a re-index.

---

## `services/docforge/.env` — API + worker

The app and worker share this file. In the containerised stack (`--profile full`), compose overrides
`POSTGRES_DSN` / `REDIS_URL` / `QDRANT_URL` / `S3_ENDPOINT_URL` with in-network hostnames, so leave those
at their `localhost` values here (they're used when running the app straight from `uv run` on the host).

> **`DOCFORGE_TAG`** is a **compose-interpolation** variable, not an app/worker knob: docker-compose reads
> it from your shell or a project-root `.env` to select the `ghcr.io/…-<svc>:${DOCFORGE_TAG:-latest}` image
> tag. It is NOT injected into the containers by default. The worker *will* read `DOCFORGE_TAG` (to stamp
> exported bundle provenance, falling back to `unknown` when unset) if you add it to this env file — but
> that is optional and unrelated to image selection.

### FastAPI

| Variable | Default | Notes |
|---|---|---|
| `FASTAPI_APP_NAME` | `DocForge` | Required (no default in config). |
| `FASTAPI_APP_VERSION` | *(inherits `DOCFORGE_TAG`, else `unknown`)* | Optional — defaults to the deployment's pinned image tag (`DOCFORGE_TAG`, the same var compose uses), so the running version matches the image that ships. An explicit value still wins. Surfaced in OpenAPI docs + `/health`. |
| `FASTAPI_DEBUG_MODE` | `false` | **Must be `false` in prod** — `true` leaks full tracebacks to clients. |
| `FASTAPI_CORS_ALLOWED_ORIGINS` | `http://localhost:10046,http://localhost:10040` | Comma-separated. |

### Authentication (API-key bearer)

| Variable | Default | Notes |
|---|---|---|
| `AUTH_ENABLED` | `false` | **Off by default** — dev + the unit suite run unauthenticated. Set `true` to gate every `/api/v1/*` route (Scalar docs + `/openapi.json` stay public). |
| `AUTH_ROOT_TOKEN` | `df_dev_root_token_change_me` | Provisioned at startup as the root user's full-access key. **Use a strong value** and rotate it. Required when `AUTH_ENABLED=true`. |
| `AUTH_KEY_CACHE_TTL_SECONDS` | `10.0` | TTL of the in-process API-key lookup cache on the authN hot path — an authenticated request skips the Postgres round-trip for this long. A revoked/deactivated key keeps working for at most this window **per process** (rotation evicts the old key's entry immediately in the app process; other processes wait out the TTL). `0` disables the cache (every request reads the DB). |
| `DESCRIBE_CACHE_TTL_SECONDS` | `30.0` | Max age of a cached `GET /collections/{id}/describe` guide (in-process, bounded LRU of 256 collections). A cached guide is also dropped as soon as the collection's change stamp moves (its `updated_at`, document count or latest document `updated_at` — i.e. an ingestion, delete, metadata value edit or collection/schema PATCH), so the TTL only bounds staleness from writes that bypass that stamp. `0` disables the cache. |

### Rate limiting (app-only)

| Variable | Default | Notes |
|---|---|---|
| `RATE_LIMIT_ENABLED` | `false` | **Off by default** — nothing is throttled out-of-box. Set `true` in prod. Limits `/api/v1/*` except the high-frequency job-poll/SSE routes, `/health`, `/metrics`, docs and static (so the UI is never throttled). |
| `RATE_LIMIT_PER_MINUTE` | `600` | Per-caller rolling-minute budget. Keyed by API-key identity when auth is on, else by client IP. |
| `RATE_LIMIT_TRUST_FORWARDED_FOR` | `false` | Key IP-based limiting on the proxy-set `X-Forwarded-For`. **Off by default** — the out-of-box deployment has no proxy, so XFF is client-forgeable; the transport peer is keyed instead. Set `true` only behind a proxy that overwrites XFF (e.g. the Caddy overlay). In-process counter — the limit is **per app instance**; run multiple replicas → use a shared store (not shipped). |

### Metrics (app-only)

| Variable | Default | Notes |
|---|---|---|
| `METRICS_ENABLED` | `true` | Exposes `GET /metrics` (Prometheus text; app + job-queue gauges). **Unauthenticated** — network-restrict it (see PROD-HARDENING §10). Set `false` to disable. Not in the OpenAPI document. |
| `METRICS_SCRAPE_TIMEOUT_SECONDS` | `5.0` | Bounds the infra-gauge refresh (queue depth / job counts / live workers) per scrape. |

### Capabilities discovery (app-only)

Backs the public `GET /capabilities` endpoint (outside `/api/v1`, unauthenticated like `/health`): it reports the running version, auth state, GPU presence and, per family, the pipeline kinds this deployment can run **now**. A kind hosted by an OPTIONAL sidecar is listed only while that sidecar's `/health` answers; the URLs below are the probe targets, memoised behind a short TTL so a burst of calls costs at most one probe round.

| Variable | Default | Notes |
|---|---|---|
| `CAPABILITIES_BGE_SERVER_URL` | `http://bge_server:80` | `/health` probe target for the embed/rerank sidecar (enables `embed:bge_server`, `rerank:cross_encoder`). |
| `CAPABILITIES_PADDLE_SERVER_URL` | `http://paddle_server:80` | `/health` probe target for the PaddleX sidecar (enables `parser:pp_structure`, `parser:paddleocr_vl`, `ocr:paddle`). |
| `CAPABILITIES_MINERU_SERVER_URL` | `http://mineru_server:80` | `/health` probe target for the MinerU sidecar (enables `parser:mineru`). |
| `CAPABILITIES_DOTS_OCR_SERVER_URL` | `http://dots_ocr_server:80` | `/health` probe target for the dots.ocr sidecar (enables `parser:dots_ocr`). |
| `CAPABILITIES_GOTENBERG_URL` | `http://gotenberg:3000` | `/health` probe target for the Gotenberg converter (enables `converter:gotenberg`). |
| `CAPABILITIES_PROBE_TIMEOUT_SECONDS` | `2.0` | Per-probe HTTP timeout — short so an undeployed sidecar fails fast. |
| `CAPABILITIES_CACHE_TTL_SECONDS` | `10.0` | How long a probe-result map is reused before the next refresh. |

### Provider egress allowlist (app + worker)

| Variable | Default | Notes |
|---|---|---|
| `PROVIDER_EGRESS_ALLOWLIST` | *(empty → guard off)* | SSRF guard over the destinations a collection's provider `base_url` may reach. A `base_url` is operator/tenant-writable, so unguarded, the health sweep (`GET /collections/{id}/health`) doubles as an authenticated port-scanner of the internal network. **Empty = allow-all** (the default, so the in-stack providers work out of the box). Set it to comma-separated host globs and/or IP/CIDR entries (e.g. `bge_server,gotenberg,paddle_server,*.trusted.example,10.0.0.0/8`) to turn the guard on: a non-listed host is reported `blocked` by the health sweep (never probed) and refused by the worker preflight before the first spend. **Set the same value on app and worker.** Recommended for untrusted-tenant deployments — see [PROD-HARDENING.md](PROD-HARDENING.md). |

> The guard is enforced at **preflight**, not per call inside the pipeline nodes (a node reads no
> config, by design). Preflight gates before any spend; pair it with network-level egress control.

### Logging (all five required)

| Variable | Default | Notes |
|---|---|---|
| `LOGGING_CONSOLE_LEVEL` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR`. |
| `LOGGING_FILE_LEVEL` | `DEBUG` | Level for file logs (when enabled). |
| `LOGGING_ENABLE_CONSOLE` | `true` | |
| `LOGGING_ENABLE_FILE` | `false` | Rotating file logs. |
| `LOGGING_LPP_FORMAT` | `ShortFormat` | `ShortFormat` \| `DebugFormat`. |

### Data stores

| Variable | Default (dev) | Notes |
|---|---|---|
| `REDIS_URL` | `redis://localhost:10042/0` | arq queue. |
| `POSTGRES_DSN` | `postgresql+asyncpg://docforge:change_me@localhost:10041/docforge` | Async DSN. Credentials **must match** `postgres.env`. |
| `DB_POOL_SIZE` | `5` | Persistent async connections kept open per process (the app, and **each** worker replica). |
| `DB_MAX_OVERFLOW` | `10` | Extra burst connections beyond the pool. `DB_POOL_SIZE + DB_MAX_OVERFLOW` is the hard per-process ceiling — the whole deployment (app(1) + `docforge_worker` × N via `--scale`) must sum **≤ Postgres `max_connections`** (compose sets `50`). E.g. app + 3 workers × (5+10) = 60 > 50 → raise `max_connections` or lower these. |
| `DB_POOL_RECYCLE_SECONDS` | `1800` | Recycle a pooled connection older than this (seconds) so a proxy/DB-side idle timeout never hands the app a dead socket. `pool_pre_ping` stays on as a per-checkout safety net. |
| `QDRANT_URL` | `http://localhost:10043` | |
| `QDRANT_API_KEY` | *(unset)* | Optional — unset for the local unauthenticated Qdrant. |
| `S3_ENDPOINT_URL` | `http://localhost:10044` | SeaweedFS (S3-compatible). |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | `CHANGE_ME_ACCESS_KEY` / `CHANGE_ME_SECRET_KEY` | SeaweedFS is **identity-authenticated**, not anonymous — these MUST match `s3_config.json`'s `identities[0].credentials[0].accessKey`/`secretKey` exactly, or every S3 call gets a 403. |
| `S3_BUCKET` | `docforge-objects` | Created at startup if missing. |
| `S3_REGION` | `us-east-1` | |
| `QDRANT_TIMEOUT_SECONDS` | `60.0` | Per-request Qdrant timeout (the client's own 5s default is too low for heavy `wait=true` upserts). Read by both app and worker. |

### Search & live streams (app-only)

| Variable | Default | Notes |
|---|---|---|
| `SEARCH_RUN_TIMEOUT_SECONDS` | `30.0` | Wall-clock cap for one inline search run. Guards a stuck/cold provider (a cold CPU embedder's first encode can breach a tight cap → 422). Raise on a slow/contended deployment. |
| `SSE_POLL_INTERVAL_SECONDS` | `0.75` | Poll cadence for the live job SSE stream (poll-backed, no message bus). |
| `DOCUMENT_UPLOAD_MAX_BYTES` | `1073741824` (1 GiB) | Deployment-wide ceiling on one uploaded document (`POST /documents`), enforced on the raw request stream **before** the multipart body is parsed and spooled to disk: a body over it (plus 2 MiB of multipart framing) is a `422` (the status the upload's size check has always answered), refused on its `Content-Length` before a byte is read or cut the instant a chunked body crosses it. A collection's own `max_file_size_bytes` still applies (`422`) below it; a collection set **above** this ceiling has no effect past it (its documents are refused at the ceiling), so raise this variable too when a collection must take larger files. The rest of a refused body is still received and discarded by the server (the bandwidth is the reverse proxy's concern). The import (`IMPORT_MAX_BUNDLE_BYTES`, `413`) and preview (`PREVIEW_MAX_BYTES`, `422`) upload routes are held to their own ceilings the same way. |
| `PREVIEW_RUN_TIMEOUT_SECONDS` | `120.0` | Wall-clock cap for one inline pipeline dry-run (`POST /collections/{id}/pipeline/preview`). The preview runs the ingest graph synchronously in the request, so this bounds a slow parse/provider. |
| `PREVIEW_MAX_BYTES` | `10485760` (10 MiB) | Hard body-size cap for a dry-run source (upload or existing doc). A larger source is a `422` — ingest it for the full pipeline instead. |
| `PREVIEW_MAX_CHUNKS` | `20` | Ceiling on how many chunks a dry-run preview returns (the rest are only counted). |
| `PREVIEW_CHUNK_TEXT_MAX_CHARS` | `2000` | Per-chunk text/context truncation ceiling in a dry-run preview. |
| `SEARCH_MAX_DISABLED_DOC_EXCLUSIONS` | `2000` | Threshold at which hiding disabled documents flips strategy. Up to this many disabled documents, search excludes them with a `must_not document_id in {…}` clause; past it that clause would bloat every query, so the facade switches to the equivalent positive `document_id in {enabled}` inclusion (the smaller set on a mostly-archived collection). Purely a performance knob — results are identical either way. |

### Document grid & jobs list (app-only)

| Variable | Default | Notes |
|---|---|---|
| `CORPUS_MAX_PAGE_SIZE` | `500` | Hard ceiling for one document-grid query page; a larger requested `limit` is clamped down to this. |
| `CORPUS_MAX_REINGEST_FANOUT` | `1000` | Per-call cap on a bulk re-ingest fan-out: a selector matching more enqueues only the first N (deterministic order) and reports `capped=true` + total `matched`. |
| `CORPUS_REINGEST_CONFIRM_THRESHOLD` | `200` | A bulk reingest matching more documents than this must carry `confirm_estimate=true`, else 409 `estimate_required` with the cost estimate summary. `0` disables. |
| `QUEUE_MAX_DEPTH` | `2000` | Backpressure: a BULK enqueue that would push the arq queue past this depth is refused 429 + `Retry-After`. A single upload/reingest is never gated. `0` disables. |
| `QUEUE_RETRY_AFTER_SECONDS` | `60` | `Retry-After` hint on a `queue_saturated` 429. |
| `QUEUE_JOB_EXPIRES_SECONDS` | `1209600` | How long a queued job may wait for a worker before arq drops its message unrun (arq's own default is 24 h, shorter than a deep backlog drains). A job whose message is lost anyway (expired, or Redis restarted without persistence) is failed by the worker's reaper as `lost_from_queue`; its document is re-ingestable. |
| `CORPUS_MAX_DELETE_SELECTION` | `10000` | Per-call cap on a bulk **delete** selection: a filter matching more deletes only the first N (deterministic order) and reports `capped=true`, so one call never materialises a 100k-id set in memory. Delete is convergent — re-run the same selector to remove the remainder. |
| `EXPLORER_MAX_BULK_CHUNK_IDS` | `10000` | Per-call cap on the explorer's bulk chunk enable/disable payload (an explicit id list). An oversized list is rejected `422` at the model boundary. Mirrors the corpus bulk-selection ceiling. |
| `JOBS_MAX_PAGE_SIZE` | `500` | Hard ceiling for one `GET /jobs` page (also the default); a larger requested `limit` is clamped down to this. |
| `TRACE_PAYLOAD_READ_MAX_BYTES` | `4194304` (4 MiB) | Read cap for the full execution-trace payload fetch route (`GET /jobs/{job_id}/events/{event_id}/payload`): a stored payload larger than this is reported `truncated` (size only, no body) instead of being returned. Defaults comfortably above the worker's per-payload capture cap (`WORKER_TRACE_PAYLOAD_MAX_BYTES`, 1 MiB) so a normally-captured payload is always served whole; the cap only guards a legacy/oversized object. |

### Cost estimate (app-only)

| Variable | Default | Notes |
|---|---|---|
| `ESTIMATE_MAX_SAMPLE_DOCUMENTS` | `2000` | Sampling ceiling for a dry-run cost estimate. When the covered set (an explicit id/filter subset, or a whole-collection scope) exceeds this, only the first N documents are measured and the result is scaled linearly to the full count — a 100k-document estimate never fetches 100k rows. Raise it for a more precise estimate on a heterogeneous corpus, at the cost of a slower call. |

### Idempotency & audit (app-only)

| Variable | Default | Notes |
|---|---|---|
| `IDEMPOTENCY_ENABLED` | `true` | Master switch for `Idempotency-Key` replay protection on mutating routes. Off → the header is ignored. |
| `IDEMPOTENCY_TTL_HOURS` | `24` | How long a stored idempotency record (and its cached response) is honoured before it expires and the key may be reused. |
| `IDEMPOTENCY_INPROGRESS_TTL_SECONDS` | `300` | How long an **in-progress** guard may sit before a retry may reclaim it. If the first execution is killed before it caches a response, its guard row would otherwise wedge every retry with a `409` until the full TTL above elapsed; past this much shorter window a retry atomically re-claims the record and re-runs. A request still running renews its guard every third of this window, so however slow it is a retry still conflicts (`409`) instead of running it twice. |
| `IDEMPOTENCY_MAX_BODY_BYTES` | `262144` (256 KiB) | Request bodies larger than this are not fingerprinted for idempotency (the route runs without replay protection). |
| `AUDIT_ENABLED` | `true` | Master switch for the audit trail: records one row per mutating API action. Off → nothing is written and `GET /audit` returns empty. |
| `AUDIT_MAX_PAGE_SIZE` | `200` | Hard ceiling for one `GET /audit` page (also the default); a larger requested `limit` is clamped down to this. |

### Worker

| Variable | Default | Notes |
|---|---|---|
| `WORKER_CONCURRENCY` | `2` | Concurrent ingestion jobs. Count each job's resume memo in the worker's memory budget: with the stage cache on, a run keeps the outputs of its paid calls (llm, vlm, structgen, figure_classify, Mistral OCR) in memory, up to 64 MiB per job plus one packed copy when it suspends, even a run that never suspends. |
| `WORKER_EMBED_MAX_INFLIGHT_PER_ENDPOINT` | `2` | Shared-embedder guard: max concurrent in-flight embed requests per endpoint (`host:port`) across every worker process (Redis lease semaphore on the Redis server clock, keys `docforge:embed:inflight:*`; each lease lives `timeout_seconds + 15` s and is released on success, but KEPT until it expires when the call times out or breaks mid-request — the embedder is still computing the abandoned request). The embed node's `max_concurrency` overrides it per collection. `0` disables. Rerank/LLM/VLM paths are deliberately NOT limited (search is latency-bound; hosted providers rate-limit themselves). |
| `WORKER_EMBED_SLOT_MAX_WAIT_SECONDS` | `600` | Longest an embed call waits for a slot. Past it the call does NOT proceed: it raises a transient slot timeout that the embed node retries with backoff like a provider timeout (never splitting the batch), so the cap holds under overload. Only a Redis outage fails open (proceeds without a slot). |
| `WORKER_QUOTA_LEDGER_ENABLED` | `true` | Shared provider-quota budget: every worker admits quota-aware provider calls against one Redis ledger per account and model (keys `docforge:quota:<account fingerprint>:<model>:*`, a model id longer than 64 characters replaced by a digest, the API key never in a key), fed by the provider's `x-ratelimit-*` headers. A call is deferred to the reset when what is left minus the calls in flight cannot cover it, refused as too large above the per-minute token limit. No share is reserved for other applications of the account. It **fails open**: Redis down, an operation slower than 5 s in total, or refusing the keys (an ACL without `~docforge:*`, warned at startup) → the call goes out without the shared budget, and only a real provider refusal parks the run. Only nodes whose quota policy is on consult it. |
| `WORKER_QUOTA_RESERVATION_SECONDS` | `300` | How long a granted quota-aware call counts against the shared budget when it is never settled (a crashed worker). A settled call frees it at once. Must be a finite number > 0. A call that may stay out longer (four times its node's `timeout_seconds`, which also bounds it) is held for that long plus 30 s, so a reservation never expires while its call is still in flight. |
| `WORKER_PARSE_MEMORY_MB` | `0` | Fallback address-space cap (MiB, `RLIMIT_AS`) for the docling parse subprocess when the collection's `parse_memory_mb` is 0. Not applied to granite (CUDA). `0` = no fallback cap (default). It bounds VIRTUAL memory, which torch/onnxruntime over-reserve: a real 6-page PDF peaked at ~5.7 GiB virtual for ~2.3 GiB resident, and a 4096 cap failed the layout-model mmap. If you enable it, start at ≥ 8192 and measure the parse child's `VmPeak`. |
| `WORKER_PARSE_RSS_LIMIT_MB` | `-1` (auto) | Resident-memory (RSS) limit (MiB) the worker's watchdog enforces on the docling **and** granite parse subprocesses (each child + any process it spawns, sampled every 0.5 s) when the collection's `parse_rss_limit_mb` is 0. Past it the child is SIGKILLed and the job fails with `error_type=ParseMemoryExceededError` (`parse_memory_exceeded: …` naming the limit and the levers: raise the limit, lighten the parse with docling `do_ocr`/`do_table_structure` off, split the document) **before** the container's OOM-killer can reap the worker. **On by default**: `-1` = auto = `max(budget − WORKER_PARSE_RSS_MARGIN_MB, min(2048, budget / 2))` where budget = cgroup v2 `/sys/fs/cgroup/memory.max` when set (and below RAM), else host RAM (8 GiB container → 6144 MiB, 12 GiB → 10240, 5 GiB → 3072, 4 GiB → 2048); `0` = off; `> 0` = explicit MiB. The effective value is logged at worker startup (`Parse RSS watchdog limit: …`). **Shared** by the parse subprocesses: the watchdog sums the parsing child with the worker's other live parse children (another flavour or `parse_memory_mb` parsing at the same time, or idle with its models loaded), so two parses can never jointly pass it; two parses of the same flavour and cap never run at once (one warm child, one parse at a time). The warm child's loaded models (~1–2 GiB) count toward it. Unlike `WORKER_PARSE_MEMORY_MB` it counts real resident pages, never torch/CUDA virtual reservations. A single 200-dpi scanned page peaks at 1.9–2.2 GiB: a worker capped at 4g (auto 2048 MiB) can lower the margin to `1024` (auto 3072 MiB, ~1 GiB left to the arq worker). |
| `WORKER_PARSE_RSS_MARGIN_MB` | `2048` | The fixed memory (MiB) the auto `WORKER_PARSE_RSS_LIMIT_MB` leaves to the worker process itself: `limit = budget − margin`, never below `min(2048, budget / 2)` (the least a parse can load its models under, capped at half a small container). The default covers the worker at rest (~0.9 GiB), its other concurrent job (`WORKER_CONCURRENCY=2`) and transient headroom. Unused when the limit is explicit or `0`. Must be `>= 0` or the worker refuses to boot. Logged with the limit at startup. |
| `WORKER_JOB_TIMEOUT_SECONDS` | `1800.0` | Global default per-run engine budget (seconds). Must be `<= WORKER_JOB_TIMEOUT_MAX_SECONDS` or the worker refuses to boot. |
| `WORKER_REBUILD_INDEX_BATCH_SIZE` | `128` | Points per Qdrant scroll/upsert batch when a `rebuild_index` job copies a collection's store into the freshly created one. |
| `WORKER_REBUILD_INDEX_WAIT_SECONDS` | `300.0` | How long a `rebuild_index` job waits for the collection's other live jobs (active when it started) to finish before it fails without touching the index. A running rebuild's own budget is `WORKER_JOB_TIMEOUT_MAX_SECONDS` (arq's hard per-job ceiling), not the ingest `WORKER_JOB_TIMEOUT_SECONDS`: the job-level watchdog reaps it only past that ceiling + `WORKER_OVER_JOB_TIMEOUT_GRACE_SECONDS`. |
| `WORKER_JOB_TIMEOUT_MAX_SECONDS` | `7200.0` | Hard ceiling any single run may request: a per-collection `job_timeout_seconds` is honoured up to this and **rejected** above it. The **API reads the same variable** (both services load this env file): creating or PATCHing a collection (`dry_run` too) with a larger `job_timeout_seconds` is a 422 naming the ceiling, and the contract schema (`GET /collections/contract-schema`) carries it as the field's `maximum`, shown in the UI form. The worker still re-checks it when a job starts. arq's outer cap derives from this value. |
| `WORKER_JOB_TIMEOUT_GRACE_SECONDS` | `60.0` | Grace added on top of the MAX job timeout to derive arq's outer per-job cap, so the engine's job timeout always fires first and arq only kills a genuinely wedged run. |
| `WORKER_HEAVY_THREADS` | `4` | Bounded thread pool for the heavy CPU stages (docling/ocr/render/chunk) dispatched via `asyncio.to_thread`. |
| `WORKER_PREFLIGHT_ENABLED` | `true` | Provider-reachability preflight (fail-fast before spend). Safe on by default: the stock pipeline ships its provider-hosted stages (enrich/metagen) OFF, so only real in-stack nodes are probed; a stage you opt in is preflighted before its first spend. Set `false` to skip reachability checks. |
| `WORKER_PREFLIGHT_CACHE_TTL_SECONDS` | `300.0` | Memoize a POSITIVE preflight per (collection, pipeline-blob hash) for this long, so a burst of documents on one warm collection probes its providers once, not per doc. Only success is cached (failures re-probe); a config change re-probes; the first/cold doc still probes. `0` disables. |
| `WORKER_NAME` | *(empty → hostname)* | Friendly display name for this worker in the fleet view (`GET /jobs/workers/live`). Set per replica (e.g. `gpu-box-1`) when running several. |
| `WORKER_TRACE_MAX_VERBOSITY` | `full` | Operator ceiling on execution-trace capture: a per-collection `trace_verbosity` is clamped to `min(collection, ceiling)`. Default `full` is PERMISSIVE — the per-collection `trace_verbosity` is authoritative (it itself defaults to `shape`, so a collection still captures only cheap summaries until it opts into `full`; nothing raw is at rest without that opt-in). Set this to `shape` to FORBID full-payload capture fleet-wide regardless of any collection's setting (privacy/cost governance). A `shape` ceiling silently no-ops every collection's `full` opt-in. |
| `WORKER_TRACE_PAYLOAD_MAX_BYTES` | `1048576` (1 MiB) | Per-payload byte cap for the **full** trace tier: a node input/output whose serialised payload exceeds this is stored truncated behind a marker (its shape summary is unaffected). Only consulted at the `full` level. |
| `WORKER_TRACE_RETENTION_DAYS` | `14` | Retention (days) for stored full-trace payloads, consumed by the `gc_trace_payloads` cron to prefix-delete a job's `trace/{job_id}/` object-store space once its jobs age past this. `0` = keep-forever: the cron is then **not registered** (same convention as the audit GC), so an out-of-box deployment never deletes trace payloads behind the operator's back. |
| `WORKER_TRACE_GC_INTERVAL_MINUTES` | `60` | How often the trace-retention GC runs (minutes), plus once at startup. Only consulted when `WORKER_TRACE_RETENTION_DAYS > 0` (the cron is otherwise absent). Lower it to reclaim aged payloads more promptly; raise it to reduce object-store churn. |
| `WORKER_TRACE_GC_BATCH_SIZE` | `500` | Maximum jobs whose payloads one GC pass reclaims — bounds a single sweep's work/round-trips so a large backlog of aged jobs is drained across successive runs rather than in one unbounded batch. Raise it to drain a big backlog faster, lower it to keep each pass lighter. |
| `WORKER_PREVIEW_RUN_TIMEOUT_SECONDS` | `0.0` (no cap) | Optional cap on a worker-side dry-run preview job (`POST /collections/{id}/pipeline/preview/jobs`). The worker runs the FULL ingest graph (docling included, after the same provider preflight as an ingestion) and persists NOTHING. Its time limit is the ingestion's own: the collection's `job_timeout_seconds`, else `WORKER_JOB_TIMEOUT_SECONDS`; a value `> 0` lowers it for every preview. A preview stopped by its limit says which setting set it and how to raise it. A long preview holds a worker slot like an ingestion does. |
| `WORKER_PREVIEW_MAX_CHUNKS` | `20` | Ceiling on how many chunks a worker preview returns (the client's `max_chunks` is clamped to this). |
| `WORKER_PREVIEW_CHUNK_TEXT_MAX_CHARS` | `2000` | Per-chunk text/context truncation ceiling in a worker preview report — keeps the returned payload bounded (mirrors the app's `PREVIEW_CHUNK_TEXT_MAX_CHARS`). |
| `WORKER_PREVIEW_MAX_BYTES` | `10485760` (10 MiB) | Size ceiling when a worker preview rehydrates an already-ingested document's original bytes — a larger original is refused rather than buffered whole (mirrors the app's `PREVIEW_MAX_BYTES`). |
| `WORKER_PREVIEW_RESULT_TTL_SECONDS` | `1800.0` | TTL (seconds) the preview job's result is retained in Redis for the client to poll (`GET …/pipeline/preview/jobs/{preview_id}`). A preview is an interactive, throwaway artefact — short by design; past it, a poll is a 404. No DB table, no migration. |

### Worker liveness & stuck-job reaper

| Variable | Default | Notes |
|---|---|---|
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | `10` | Heartbeat tick interval. Kept well below `WORKER_ALIVE_THRESHOLD_SECONDS`. |
| `WORKER_ALIVE_THRESHOLD_SECONDS` | `30` | A heartbeat fresher than this reads as `alive` (app-side). Must stay `>>` the heartbeat interval (three-missed-ticks rule). |
| `WORKER_PRUNE_STALE_SECONDS` | `180` | A heartbeat frozen past this is pruned (worker deleted + dropped from the fleet view). Read by **both** app and worker (same env → consistent "off" window). Keep well above the alive threshold. |
| `WORKER_HEALTH_CHECK_INTERVAL_SECONDS` | `30` | arq writes a health record to Redis every N seconds; `arq … --check` reads it for the container healthcheck. |
| `WORKER_REAP_ENABLED` | `true` | Stuck-job reaper cron: fails RUNNING jobs idle past the stale cutoff and releases their document to FAILED. It is also the safety net of a `waiting` job (queued again when its resume task is lost, failed after 14 days of waiting). Set `false` to skip the reaper (cron not registered). |
| `WORKER_QUOTA_MAX_STALLED_WAITS` | `5` | A job that waits on a provider quota this many times **in a row** without keeping one new paid output fails (`provider_quota_no_progress`, document re-ingestable) instead of waiting again. A wait on a busy provider or a closed schedule window never counts. **Must be `>= 1`**. |
| `WORKER_REAP_STALE_SECONDS` | `1200` | A RUNNING job idle longer than this **on a dead/absent-heartbeat worker** is reaped (`worker_killed`). **Must be `>= 60`** (the worker refuses to boot below that). 1200s (20m) sits above the slowest observed single-doc run. |
| `WORKER_OVER_JOB_TIMEOUT_GRACE_SECONDS` | `300.0` | Job-level watchdog grace. The reaper's **second, heartbeat-independent** condition fails a RUNNING job **on a live worker** whose total age exceeds its effective job timeout (per-collection `job_timeout_seconds`, else `WORKER_JOB_TIMEOUT_SECONDS`) **plus this grace** — the backstop for a wedged native stage arq's async cancel cannot kill, which a fresh heartbeat would otherwise protect forever (`job_timeout_exceeded`). Generous so a job the engine is about to cancel cleanly at its job timeout is never falsely reaped; it never shortens a job's real job timeout. |
| `WORKER_REAP_INTERVAL_MINUTES` | `5` | Reaper cron cadence (runs on every Nth minute of the hour; also once at startup). |

### Artifact cache & partial re-run

The worker can cache a stage's expensive artefact (e.g. the parsed IR) and replay it on a later run
instead of recomputing. The cache is keyed on content + config + collection, so a wrong hit is
impossible and it is safe to leave on out-of-box. It never self-deletes on the hot path — a cron
bounds it by TTL (LRU on last hit) and a per-collection byte cap, then reclaims any S3 stage-artefact
blob whose last pointer was removed.

| Variable | Default | Notes |
|---|---|---|
| `WORKER_CACHE_ENABLED` | `true` | Master switch for the stage-artefact cache. Off (or on a forced reingest) → no stage is served from or stored into the cache. On, every job also keeps its paid outputs (model calls, ForEach items included) when its run is suspended, scoped to that job, so its resume is served them instead of paying again (a forced reingest included: the memo never crosses jobs); off, a resume pays them again. |
| `WORKER_ARTIFACT_GC_ENABLED` | `true` | Cache-GC cron: evicts by TTL (LRU) + the per-collection byte cap, then sweeps any S3 stage-artefact blob whose last pointer was removed. Set `false` to skip the sweep (cron not registered). |
| `WORKER_ARTIFACT_GC_INTERVAL_MINUTES` | `60` | Cache-GC cron cadence (runs on every Nth minute of the hour; also once at startup, so a backlog left while the sweep was off is cleared promptly). |
| `CACHE_TTL_DAYS` | `30` | TTL (days) for a cached artefact, measured from its last hit (else its creation). A row untouched longer is evicted. `0` disables the TTL pass (the size cap still bounds growth). |
| `CACHE_MAX_BYTES_PER_COLLECTION` | `5000000000` (5 GB) | Per-collection byte ceiling for cached artefacts. Over it, the least-recently-used rows are evicted until under. `0` disables the size cap. |
| `CACHE_BLOB_GRACE_MINUTES` | `10` | Grace window the orphan-blob sweep leaves before reclaiming a stage-artefact blob: blobs younger than this are skipped, so a concurrent store (bytes + row first, pointer after) is never swept mid-flight. It only needs to exceed the store's put→pointer-commit gap (milliseconds); the generous default makes the race impossible in practice. **Lowering it risks reclaiming a blob still being written.** |

### Collection export / import (portable `.dcexport` bundles)

| Variable | Default | Notes |
|---|---|---|
| `IMPORT_STAGING_PREFIX` | `collection-imports` | S3 key prefix an uploaded import bundle is staged under before the worker consumes it (app-side). |
| `IMPORT_MAX_BUNDLE_BYTES` | `5368709120` (5 GiB) | Hard ceiling on an uploaded import bundle; the spool aborts with a 413 past this and stages nothing (app-side). |
| `IMPORT_STAGING_TTL_SECONDS` | `86400` (24 h) | How long a **staged** import bundle (the S3 object written before the worker runs) is retained before the transfer GC may reclaim it, along with its tracking row (app-side). A successful import deletes its staged object as soon as it finishes; this horizon is what stops a failed or abandoned import from leaking the object forever. The worker downloads the bundle at the very start of its run, so it never truncates an in-flight import. |
| `IMPORT_MAX_DECOMPRESSION_RATIO` | `100` | Decompression-bomb guard on import: the extracted bundle may be at most this multiple of the compressed `.dcexport` size on disk (already capped by `IMPORT_MAX_BUNDLE_BYTES`). A hostile bundle is refused **mid-extraction**, before it can fill the worker's disk (worker-side). `100` is generous for real corpora — JSONL plus already-compressed blobs rarely exceed ~10x. |
| `IMPORT_MAX_MEMBERS` | `500000` | Hard ceiling on the number of members (files) a bundle may contain — bounds inode/handle exhaustion from a bundle of millions of tiny entries, independently of their total size (worker-side). |
| `EXPORT_BUNDLE_PREFIX` | `collection-exports` | S3 key prefix a produced export bundle is published under (worker-side). |
| `EXPORT_COMPRESSION` | `zstd` | Bundle compression codec: `zstd` or `none` (worker-side). |
| `EXPORT_TTL_SECONDS` | `604800` (7 days) | How long an exported bundle is retained before it may be GC'd (worker-side). |
| `WORKER_TRANSFER_GC_ENABLED` | `true` | Reclaim expired export bundles (S3 object + `collection_transfer` row) on a cron. Set `false` to skip the sweep (cron not registered). |
| `WORKER_TRANSFER_GC_INTERVAL_MINUTES` | `15` | Transfer-GC cron cadence (runs on every Nth minute of the hour; also once at startup). |
| `WORKER_TRANSFER_REAP_STALE_SECONDS` | `10800` (3 h) | Staleness horizon for the stuck-**transfer** reaper: a `collection_transfer` row left RUNNING this long past its last write is marked `failed`, recovering a row that a worker hard-kill or arq timeout stranded (neither runs the task's cleanup, so the row would never turn terminal and its staged bundle would never be GC'd). A transfer row has no heartbeat, so this **must exceed** arq's hard job ceiling (`WORKER_JOB_TIMEOUT_MAX_SECONDS` + `WORKER_JOB_TIMEOUT_GRACE_SECONDS`) or a legitimately long transfer would be falsely reaped — the worker validates this at boot. Uses `WORKER_REAP_ENABLED` as its master switch. |

### Audit & idempotency GC (worker)

| Variable | Default | Notes |
|---|---|---|
| `AUDIT_RETENTION_DAYS` | `0` | Age (days) past which an audit row is swept. `0` (default) disables retention entirely — the sweep becomes a no-op and audit rows are kept forever. |
| `WORKER_AUDIT_GC_ENABLED` | `true` | Master switch for the audit-retention sweep cron. On by default but a no-op unless `AUDIT_RETENTION_DAYS > 0`. Set `false` to skip it (cron not registered). |
| `WORKER_AUDIT_GC_INTERVAL_MINUTES` | `60` | Audit-GC cron cadence (runs on every Nth minute of the hour; also once at startup). |
| `JOB_HISTORY_RETENTION_DAYS` | `0` | Age (days) past which a TERMINAL job and its `job_stage_event` timeline are pruned. `0` (default) = keep forever (cron not registered). Set >0 to bound the fastest-growing tables. Prunes only terminal jobs old enough that their trace payloads are already GC-eligible, so no un-GC'd S3 trace object is orphaned. |
| `WORKER_JOB_HISTORY_GC_ENABLED` | `true` | Master switch for the job-history prune cron. On by default but a no-op unless `JOB_HISTORY_RETENTION_DAYS > 0`. |
| `WORKER_JOB_HISTORY_GC_INTERVAL_MINUTES` | `60` | Job-history GC cron cadence (phase-shifted against the other worker crons; not at startup). |
| `WORKER_IDEMPOTENCY_GC_ENABLED` | `true` | Reclaim expired idempotency records (each stamped `now + IDEMPOTENCY_TTL_HOURS`) on a cron. Set `false` to skip the sweep (cron not registered). |
| `WORKER_IDEMPOTENCY_GC_INTERVAL_MINUTES` | `60` | Idempotency-GC cron cadence (runs on every Nth minute of the hour; also once at startup). |

### `postgres.env` and `s3_config.json`

`postgres.env` holds `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` for the Postgres container —
the password **must match** the one in `POSTGRES_DSN`. `s3_config.json` is the SeaweedFS S3 identity
(placeholder locally). Both have `.example` templates.

---

## `services/bge_server/.env` — embedding & rerank host

All variables have safe defaults; the service starts with no `.env` at all.

> **Build variant** is chosen at **image build time**, not via `.env`: `docker compose build bge_server`
> (CPU, ~2 GB) or `docker compose build --build-arg TORCH_VARIANT=gpu bge_server` (CUDA 12.4, ~9.5 GB).
> Set `BGE_DEVICE=cuda` when using the GPU image.

| Variable | Default | Notes |
|---|---|---|
| `BGE_M3_MODEL` | `BAAI/bge-m3` | Dense + sparse embedding model. |
| `BGE_RERANKER_MODEL` | `BAAI/bge-reranker-v2-m3` | Cross-encoder reranker. |
| `BGE_LOAD_RERANKER` | `true` | Set `false` on an embed-only deployment to skip downloading/loading the reranker entirely (no resident RAM, no 30-120s load time). `POST /rerank` then returns a clean HTTP 503 instead of crashing; `GET /health` still reports ready once the embed model alone is loaded. |
| `BGE_M3_REVISION` / `BGE_RERANKER_REVISION` | *(pinned SHAs)* | Pin each model to an exact HF commit (supply-chain control) via `snapshot_download`. Set empty to float on `main`. |
| `BGE_DEVICE` | `auto` | `auto` (GPU if present, else CPU) \| `cuda` (require GPU, fail loud) \| `cpu`. |
| `BGE_FP16` | `false` | Gated to CUDA — forced off on CPU with a warning. |
| `BGE_M3_MAX_LENGTH` | `2048` | Max token length for encode. |
| `BGE_MAX_BATCH_SIZE` | `32` | Dynamic-batching: max units per model call. |
| `BGE_MAX_WAIT_MS` | `10` | Batch-formation window (ms); `0` = dispatch immediately. |
| `BGE_MAX_QUEUE_SIZE` | `8` | Max pending requests in the per-op bounded wait queue. When full, `submit()` raises `QueueFullError` → HTTP 503 with `Retry-After` immediately. Raise on a high-traffic GPU server. Must be `>= 1`. |
| `BGE_RETRY_AFTER_SECONDS` | `2` | `Retry-After` value on a 503 overload response. `>= 0`. |
| `BGE_MAX_CONCURRENT` | `0` | Global cap on simultaneous forward passes (embed + rerank). `0` = auto: 1 on CPU, else one per loaded model. |
| `BGE_SUB_BATCH_SIZE` | `0` | Texts/pairs per model call; abandoned (disconnected) work is dropped between calls. `0` = auto: 8 on CPU, unsplit elsewhere. |
| `BGE_SMALL_REQUEST_MAX_ITEMS` | `4` | Requests with at most this many texts/pairs use a priority lane ahead of bulk batches. `0` = off. |
| `BGE_DISCONNECT_POLL_SECONDS` | `0.25` | Client-disconnect poll interval while a request waits on the engine. Must be `> 0`. |
| `BGE_KEEPWARM_SECONDS` | `45` | Keep-warm interval (s): a background task runs a tiny forward pass on every model so weights stay resident and callers never pay a 30–50 s cold page-in. `0` disables it. Must be `>= 0`. |
| `BGE_TORCH_NUM_THREADS` | `0` | `0` = auto, derived from the container's cgroup CPU quota. |
| `BGE_GZIP_ENABLED` | `true` | Enable/disable response gzip compression. Internal docker-bridge link — bandwidth isn't the bottleneck, so this stays on but cheap by default rather than off. |
| `BGE_GZIP_LEVEL` | `1` | zlib compress level (`1`-`9`) used when `BGE_GZIP_ENABLED=true`. `1` is deliberately far below Starlette's default (`9`, zlib's max) — the max level burns real event-loop CPU for marginal extra bytes saved on an internal hop. |
| `LOGGING_*` | see file | Same logging knobs as above. |

---

## `services/mcp/.env` — MCP server

A pure HTTP client of the DocForge API — no DB/S3 secrets.

| Variable | Default (code) | Notes |
|---|---|---|
| `DOCFORGE_API_URL` | `http://localhost:8000` | The DocForge API the MCP talks to. The shipped `.env.example` sets the in-network service name `http://docforge_app:8000` for the compose service. |
| `MCP_API_TIMEOUT_S` | `60` | Outbound request timeout. |
| `MCP_TRANSPORT` | `stdio` | `stdio` (local Claude Desktop/Code) \| `streamable-http` (container service). The shipped `.env.example` sets `streamable-http` for the compose service. |
| `MCP_HOST` / `MCP_PORT` / `MCP_HTTP_PATH` | `0.0.0.0` / `9000` / `/mcp` | HTTP transport binding (`MCP_PORT` is the container-internal port, published on host `10048`). |
| `MCP_UPLOAD_DIR` | *(unset)* | The ONLY local directory the `file_path` argument of the path-based `upload_document` / `import_collection` tools may resolve into over `streamable-http`. Unset → those path-based tools are refused over HTTP (no "read anything the container sees" fallback); ignored on stdio. Remote callers with only the file's bytes use `upload_document_bytes` / `import_collection_bytes` instead. |
| `MCP_MAX_INLINE_UPLOAD_BYTES` | `104857600` (100 MiB) | Decoded-size ceiling for the `content_base64` argument of `upload_document_bytes` / `import_collection_bytes`. base64 decode materializes the whole payload in the MCP process before any server-side cap runs, so this bounds inline-upload memory; a larger file must be staged and sent via the path-based tool. |
| `DOCFORGE_API_TOKEN` | *(unset)* | **stdio-only fallback.** Outbound bearer used only when running over stdio (no `Authorization` header exists there to forward). In `streamable-http` mode it is never used to serve a request — every incoming request MUST carry its own `Authorization: Bearer <docforge-api-key>`, or the MCP refuses it with 401. Never set this to `AUTH_ROOT_TOKEN` (or any root key) for a networked deployment. Auto-masked in logs. |

> **Access control.** The MCP has no auth of its own — it forwards each caller's own DocForge API
> key upstream, so a caller gets exactly that key's scope. An HTTP request with no bearer is
> refused (401); it never falls back to a shared/local token. See [mcp.md](mcp.md#access-control).

See the [MCP guide](mcp.md) for running and connecting a client.

---

## `services/paddle_server/.env` — PP-StructureV3 layout-parsing sidecar

An optional escalation-parser micro-service (mirrors `bge_server`): a pure PaddleX model host with no
DB/S3 secrets. All variables have safe defaults — it starts with no `.env` at all. It is reached in-network
at `http://paddle_server:80` (dev host port `10049`) and is only exercised when a collection's parse stage
selects the `pp_structure` brick. See [architecture.md](architecture.md) and
[deployment-resources.md](deployment-resources.md) for the parser role and resource footprint.

> **Build variant** is chosen at **image build time**, not via `.env`: `docker compose build paddle_server`
> (CPU, ~2.3 GB) or `docker compose build --build-arg TORCH_VARIANT=gpu paddle_server` (CUDA 12.6, ~4–5.5 GB).

| Variable | Default | Notes |
|---|---|---|
| `PADDLE_PDX_CACHE_HOME` | `/models` | Directory PaddleX caches every downloaded inference model under (`official_models/` subdir). Mounted as a named volume so weights persist. |
| `PADDLE_PDX_MODEL_SOURCE` | `huggingface` | Model hoster: `huggingface` \| `bos` \| `aistudio` \| `modelscope`. |
| `PADDLE_OCR_LANG` | `en` | OCR recognition language passed to the PaddleX pipeline (e.g. `en`, `ch`). |
| `PADDLE_USE_TABLE_RECOGNITION` | `true` | Optional table-recognition sub-pipeline. |
| `PADDLE_USE_FORMULA_RECOGNITION` | `false` | Optional formula-recognition sub-pipeline. |
| `PADDLE_USE_SEAL_RECOGNITION` | `false` | Optional seal-recognition sub-pipeline. |
| `PADDLE_USE_DOC_ORIENTATION_CLASSIFY` | `false` | Optional document-orientation classification. |
| `PADDLE_LOCK_WAIT_TIMEOUT_SECONDS` | `290` | Max seconds a `/layout-parsing` request waits for the shared predict lock before the router returns HTTP 503 (PaddlePaddle inference is not thread-safe). Must be `> 0`. |
| `PADDLE_MAX_BODY_BYTES` | `104857600` | Hard ceiling (bytes, default 100 MiB) on the request body `/ocr` and `/layout-parsing` will buffer. An oversized upload is refused HTTP 413 (before/while reading) instead of OOMing the container. |
| `LOGGING_*` | see file | Same five logging knobs as above (all default: `INFO`/`DEBUG`/`true`/`false`/`ShortFormat`). |

---

## `services/mineru_server/.env` — MinerU2.5-Pro layout-parsing sidecar (GPU-only, opt-in)

MinerU2.5-Pro is a **GPU-only** VLM document parser served by the `mineru_server` sidecar. It is reached
in-network at `http://mineru_server:80` (dev host port `10053`) and is only exercised when a collection's
parse stage escalates to the `mineru` parser. It is **off by default**: it never starts under `--profile
full` — enable it with the opt-in compose profile `--profile mineru`.

> **Build variant** is chosen at **image build time**, not via `.env`: `docker compose build mineru_server`
> (CPU image — import/health only; the VLM backend needs CUDA) or with `--build-arg TORCH_VARIANT=gpu`
> (CUDA 12.6 for Tesla V100 sm_70).

| Variable | Default | Meaning |
|---|---|---|
| `MINERU_MODEL_CACHE_HOME` | `/models` | Directory MinerU caches downloaded weights under (named volume so they persist). |
| `MINERU_MODEL_SOURCE` | `huggingface` | Model hoster: `huggingface` \| `modelscope`. |
| `MINERU_BACKEND` | `vlm-transformers` | Inference backend — the MinerU2.5-Pro VLM. |
| `MINERU_LANG` | `ch` | OCR/recognition language hint passed to MinerU. |
| `MINERU_REQUIRE_GPU` | `true` | Fail fast at startup if no CUDA device is visible (the VLM backend is GPU-only). |
| `MINERU_LOCK_WAIT_TIMEOUT_SECONDS` | `590` | Max seconds a `/parse` request waits for the shared predict lock before HTTP 503. Must be `> 0`. |
| `MINERU_MAX_BODY_BYTES` | `104857600` | Hard ceiling (bytes, 100 MiB) on the `/parse` request body; oversized → HTTP 413. |
| `LOGGING_*` | see file | Same five logging knobs (defaults `INFO`/`DEBUG`/`true`/`false`/`ShortFormat`). |

---

## `services/dots_ocr_server/.env` — dots.ocr layout-parsing sidecar (GPU-only, opt-in)

dots.ocr is a **GPU-only** 3B VLM document parser (served via HuggingFace `transformers`, fp16 + SDPA)
behind the `dots_ocr_server` sidecar, reached in-network at `http://dots_ocr_server:80` (dev host port
`10054`), exercised only when a collection's parse stage escalates to the `dots_ocr` parser. **Off by
default** — never starts under `--profile full`; enable with the opt-in compose profile `--profile dots_ocr`.

> **Build variant** is chosen at **image build time**: `docker compose build dots_ocr_server` (CPU image —
> import/health only; the VLM needs CUDA) or with `--build-arg TORCH_VARIANT=gpu` (CUDA 12.6, Tesla V100
> sm_70). Served via `transformers`, not vLLM — vLLM ≥0.11 dropped Volta (sm_70) support; transformers on
> torch cu126 still runs on the V100. MIT-licensed model `rednote-hilab/dots.ocr`.

| Variable | Default | Meaning |
|---|---|---|
| `DOTS_OCR_MODEL_CACHE_HOME` | `/models` | Directory the model weights cache under (named volume so they persist). |
| `DOTS_OCR_MODEL_PATH` | `rednote-hilab/dots.ocr` | HF repo / local path of the dots.ocr VLM weights. |
| `DOTS_OCR_RENDER_DPI` | `200` | DPI at which PDF pages are rasterised to images before inference. |
| `DOTS_OCR_MAX_PAGES` | `0` | Per-request page cap (`0` = no cap); pages past the cap are not even rendered. |
| `DOTS_OCR_MAX_TOKENS` | `16384` | Max generation tokens per page for the VLM. |
| `DOTS_OCR_IMAGE_FACTOR` | `28` | Qwen2-VL smart-resize granularity — each resized page side is a multiple of this. |
| `DOTS_OCR_MIN_PIXELS` | `3136` | Lower bound on the smart-resized page pixel count (the frame the model sees). |
| `DOTS_OCR_MAX_PIXELS` | `11289600` | Upper bound on the smart-resized page pixel count (bbox divisor + transformers processor budget). |
| `DOTS_OCR_REQUIRE_GPU` | `true` | Fail fast at startup if no CUDA device is visible (the VLM is GPU-only). |
| `DOTS_OCR_MAX_BODY_BYTES` | `104857600` | Hard ceiling (bytes, 100 MiB) on the `/parse` request body; oversized → HTTP 413. |
| `DOTS_OCR_LOCK_WAIT_TIMEOUT_SECONDS` | `590` | Max seconds a `/parse` waits for the single predict lock before HTTP 503 (back-pressure). |
| `LOGGING_*` | see file | Same five logging knobs (defaults `INFO`/`DEBUG`/`true`/`false`/`ShortFormat`). |

---

## Ports (dev)

| Service | Host port |
|---|---|
| API (`docforge_app`) | `10040` |
| PostgreSQL | `10041` |
| Redis | `10042` |
| Qdrant | `10043` |
| SeaweedFS | `10044` |
| Gotenberg | `10045` |
| Frontend | `10046` |
| bge_server | `10047` |
| MCP | `10048` |
| paddle_server | `10049` |
| Grafana (optional telemetry add-on) | `10050` |
| Prometheus (optional telemetry add-on) | `10051` |
| Loki (optional telemetry add-on) | `10052` |
| mineru_server (GPU-only, opt-in `mineru` profile) | `10053` |
| dots_ocr_server (GPU-only, opt-in `dots_ocr` profile) | `10054` |

Production closes the data-plane ports (postgres/redis/qdrant/seaweedfs) **and Gotenberg** — the latter
is an unauthenticated conversion API and an SSRF pivot, so it is reached only via the in-network
`gotenberg` alias and its `10045` host port is published solely by `compose/overlays/compose.dev.yml`. Only the
API (and optionally the MCP) are exposed in production. See [deployment.md](deployment.md). The telemetry ports are only published when
`compose/overlays/compose.telemetry.yml` is layered on top of a scenario — see
[compose/README.md](../compose/README.md#the-telemetry-stack).
