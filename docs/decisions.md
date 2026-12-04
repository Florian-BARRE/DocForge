# Decisions

The technical decisions recorded in this repository (merged pull requests and the living docs), newest
first, one line each with its reason and its source. Apply them; a change that reverses one is a new
decision for the maintainer.

## 04/12/2026

- **A worktree gets a minimal `orca.yaml`**: setup only copies the local env files (`.env`,
  `services/docforge/.env`), installs and starts nothing; archive stops only the compose stack the
  worktree recorded, volumes kept. The per-worktree dev stack removed by #354 does not come back.
- **A parked job is served as a `wait` object of codes, and only due work is backlog**: a `waiting`
  job and its document carry `wait` (`reason`, `resume_at`, `since`, `count`, `stage`, `scope`),
  rebuilt at read from the job row: an unknown reason reads `unknown`, the scope is a closed set (`model`
  as a short name that is neither host-like nor credential-shaped, `dimension` and `window` as their
  enum codes) and the stage a stage id, anything else dropped, so no provider message, URL, host or
  key reaches a client, old rows included. The field is additive (an SDK 0.32.0 parses every response). The arq queue depth counts
  only the messages due now (`ZCOUNT` up to now, not `ZCARD`): the deferred resume task of a waiting job
  is not backlog, so parked jobs never make the bulk admission answer `429 queue_saturated` nor inflate
  `docforge_arq_queue_depth`; `docforge_jobs_waiting` and `GET /jobs/queue`'s `waiting` count them.
- **Quota-aware provider calls are opt-in per node, and only a refusal is sent again**: a node's
  `quota` policy (`QuotaPolicy`, absent from the stored blob while unset) selects `mode: off` (the
  default: the client, its SDK retries and every error exactly as before, the characterization
  goldens unchanged) or `headers`. In `headers` the openai SDK's own retries are off and
  `QuotaAwareCall` owns the loop: each attempt is admitted by the shared budget (windowed by the
  node's allowed hours), its response headers feed the budget, and a quota or busy refusal (429, 503
  with `Retry-After`: nothing was processed, nothing counted) waits in place up to
  `max_inline_wait_seconds` (90 s) or suspends the run. A timeout, a transport error or a 5xx is never
  resent by this loop (it may have been processed); the VLM's own loop keeps its previous behaviour.
  A billing refusal (`error.code` or `error.type` naming the credit or a spending limit, even on a
  429), a request above the per-minute token limit and a 429 with no access to the model fail at once
  with a named error and a public category (`provider_billing`, `provider_request_too_large`,
  `provider_auth_failed`). Each attempt is bounded by, and holds its reservation for, four request
  timeouts (the ledger keeps a reservation at least 30 s longer than the hold), so a reservation never
  expires while its call is out, whatever the node's timeout.
- **One shared quota budget per account and model, kept in Redis, failing open**: N workers each
  retrying into a budget the provider already reported spent waste calls and, on a daily cap, the
  day's requests. The ledger (`RedisQuotaLedger`, the worker's `QuotaGate`) stores what the last
  `x-ratelimit-*` headers said and the calls in flight, and defers a call to the reset when they cannot
  cover it. The headers stay the truth: no share is reserved for the account's other applications,
  and two spellings of one model (an alias and its id) are two ledgers the next header recalibrates.
  It is written with WATCH/MULTI transactions like the embed limiter, not a Lua script: the same
  pattern, ordinary commands for the Redis ACL, and testable with the fakeredis already in the dev
  group. Redis unreachable, slow (5 s) or refusing `~docforge:*` grants the call without the budget,
  warned once: a real refusal still parks the run.
- **Allowed hours live in a node's quota policy, not on the collection row**: a window such as 22:00
  to 04:00 Paris time (`AllowedHours`, read on the timezone's wall clock, across midnight and
  daylight-saving changes; an empty window is refused) is a per-node setting of the pipeline blob, so a
  profile sets it per collection with no migration. Outside it a call is deferred to the next opening
  with the reason `schedule_window` (`QuotaWaitReason`, the closed set of wait reasons a parked job
  records). `tzdata` is a direct dependency, so the window does not rely on the image's zone files.
- **A suspended run resumes from the start and is served what it already paid for**: a node raises
  `RunSuspended` and the engine lets it out of the run, so a wait never leaves a worker slot held for
  hours; the worker parks the job and queues one resume task deferred to the resume time, under the
  same deterministic id as the quota resumer's (arq refuses the second, so the two never double a
  run). Resuming mid-graph was not kept: the stage outputs live in memory. Without more, a stage
  needing more paid calls than one quota window gives would restart from its first item at every
  resume and never finish (a ForEach of 4 paid items at 2 calls a day paid 10 calls in 5 days and kept
  none). So every resume makes progress: the paid-call nodes (`MEMOIZE`: llm, vlm, structgen,
  figure_classify, Mistral OCR) are memoized at any depth, ForEach items included, in the existing
  artifact cache (`run_memo` rows, no migration: the column is a VARCHAR), as ONE cumulative artefact
  written only when a run suspends (a run that never waits writes nothing) and read back by its
  resume. The memo is keyed by the job and the pipeline's fingerprint: another job, a re-ingest or a
  pipeline edited during the wait never reuses a model output, so a forced run keeps its memo too;
  the cache GC bounds the rows, and the memo is capped (20 000 entries, 64 MiB). With the cache off
  (`WORKER_CACHE_ENABLED=false`), a resume pays again.
- **A job that waits without progress fails instead of spending the quota for 14 days**: a quota wait
  whose run kept no new paid output is a stalled wait; `job.wait_stalled` (migration `d7a2c5e9f1b3`)
  counts them in a row, reset by a wait that kept something. At `WORKER_QUOTA_MAX_STALLED_WAITS`
  (default 5, a worker setting: a shared quota drained by the account's other users must not fail a
  job too fast) the job fails `provider_quota_no_progress` (a public category, document
  re-ingestable). A wait on a busy provider or a closed schedule window never counts.
- **A ForEach that aborts cancels its other items**: an item that suspends cancels the others (they
  would otherwise keep spending unobserved); several suspended items resume at the latest instant
  (earlier would be refused again); any other abort (the cooperative-cancel guard, an engine
  invariant) wins over a wait, whichever item raised it.

## 03/12/2026

- **A job whose provider quota is exhausted waits (`waiting`) instead of failing**: a quota window of a
  day or more (a daily request cap) would fail every job until the next day. A `waiting` job is live
  and unclaimed: it keeps its document's active-job lock (the three partial indexes over the live
  states now list `waiting`, migration `c4d8e2f6a9b1`), no worker holds it, a cancel terminates it at
  once, and the ordinary claim takes it back (`mark_running` admits `pending` and `waiting`). The live
  and unclaimed sets have one owner each (`JobStatus.active()`, `JobStatus.unclaimed()`), pinned against
  the index predicates by a test. Neither the heartbeat nor the lost-queued reaper sees it; the
  reaper's quota resumer queues again a due job whose resume task was lost (a deterministic task id, so
  a task that exists is never doubled) and fails one still waiting 14 days after its first wait
  (`provider_quota_wait_expired`, a public failure category). The wait is recorded as reason codes,
  never a provider message, URL or key. A cooperative cancel is never lost across a wait: a job whose
  cancel was requested is never parked, a parked job is never claimed back once its cancel is
  requested, and the resumer then cancels it. A resume replays the run's task arguments from the row,
  not from the lost message: the claim records `force` and the correlation id (`job.force`,
  `job.correlation_id`).
- **A waiting job keeps its collection busy for an index rebuild**: the rebuild admission refuses a
  collection with any live job (`CollectionBusyError`), and a waiting job is live, for up to the 14-day
  ceiling. A rebuild then needs the waits cancelled first; letting the rebuild run would let a resumed
  job write into a store being copied.
- **Clients need SDK 0.32.0 or later once jobs wait**: `DocumentStatus` gains `waiting`. SDK 0.32.0 and
  later parse an unknown value as `UNKNOWN`; SDK 0.31.x and earlier have a strict enum and fail
  validation on a `waiting` document. The release that lets the worker park jobs says so in its notes.
- **A document is resent to a model server only when it never reached the server's work**: a model
  server is one process that can die on a large document (out of memory) and keeps computing a request
  its caller abandoned, so the sidecar parsers and `ocr.paddle` (`ModelServerCall`) resend only after a
  refused or timed-out connection or the loading gate's 503. A read timeout, a connection cut
  mid-request, a 5xx or a busy server's 503 fail the node at once and the graph's escalation decides:
  before, the transient retry and the startup wait together could send the same document up to six
  times to a server that had just died on it. A busy server's 503 ("server overloaded", same
  `Retry-After`) is no longer read as a start; the loading gate's error text tells them apart. The
  embedder keeps its own retry and split (a batch of texts, not a document).
- **An upload route's size ceiling is enforced on the request stream, before the multipart body is
  parsed**: FastAPI receives and spools a whole multipart body to disk before the handler runs, so a
  handler-side cap protected neither the disk nor the bandwidth. `BodyLimitMiddleware`
  (`app/backend/libs/bodylimit/`) refuses a declared `Content-Length` over the route's ceiling without
  reading a byte and cuts a chunked body the instant it crosses it. A document's ceiling is per
  collection and the collection is named inside the body, so the stream is held to a new
  deployment-wide `DOCUMENT_UPLOAD_MAX_BYTES` (1 GiB) and the handler still applies the collection's
  smaller one. Each route keeps the status its own size check always answered (`422` for a document and
  a preview source, `413` for an import bundle), so released SDKs map it as before. A unit guard fails
  when a multipart route of the OpenAPI document has no ceiling. It protects the disk and the parser,
  not the bandwidth: the rest of a refused body is still received and discarded by the server, because
  closing the connection mid-upload makes HTTP clients (the SDK) see a connection reset instead of the
  refusal; bounding the bandwidth is the reverse proxy's concern.
- **An `Idempotency-Key` record is scoped by the concrete path and owned by its claim clock**: the
  record's `path` is the request path with its ids, not the route template, because one key reused on
  two collections replayed the first collection's response and never ran the second. The in-progress
  record's `created_at` is its owner's claim clock: the running request renews it every third of
  `IDEMPOTENCY_INPROGRESS_TTL_SECONDS`, so only a request that died is reclaimed (a slow one was run
  twice), and complete, renew and delete match on it, so an owner that lost the record never
  overwrites or drops the new owner's; a stale record is only reclaimed by the same body (else `422`).
  No migration: rows written with a template path stop matching and age out through the GC. The
  responses and codes are unchanged, so released SDKs are unaffected.
- **The routers receive their per-request settings, read once by the entry point**: `app/entrypoint.py`
  builds one `RouteSettings` (paging ceilings, bulk and queue-admission bounds, preview caps, job read
  settings, import staging, service identity and debug switch) and publishes it as
  `CONTEXT.route_settings`; no router nor the error handler reads `RUNTIME_CONFIG`. Four reads stay,
  because they are OpenAPI contract values fixed when a route or a model is declared, before the
  composition root runs: the `limit` defaults of `GET /audit`, the explorer document list and
  `GET /jobs`, and the `chunk_ids` bound of the bulk chunk toggle. Removing them means building those
  routers in factories, a separate decision. Tests override a value on `CONTEXT.route_settings`.
- **A failure text reaches a caller without `read_technical` only as a public category**: a job's
  `error` (job list and status) and a document's `failure_reason` are served as a fixed sentence of a
  closed category derived from the stored `error_type` (`provider_unreachable`, `timeout`,
  `invalid_configuration`…) with the job id as reference, instead of the raw message with its URLs
  masked by patterns, because a provider message can carry anything a pattern misses; the search
  `424`/`503`/`504`/`422` serve a fixed sentence and the request's correlation id. A `read_technical`
  key (the restricted operations surface: collection health, traces, the job stream) still gets the
  raw text, because it is how an operator diagnoses a provider fault, with the credentials redacted at
  read time (URL userinfo, secret query parameters, bearer tokens). Stored rows are unchanged; the
  rule applies at read time. The response shapes and codes are unchanged, so released SDKs are
  unaffected. The same rule covers a chunk toggle's `search_sync_error`; a failed replay's document
  `warning_reason` is a fixed sentence naming the stage (old raw rows rewritten at read time); a
  cancelled job reads `cancelled` from its status. On the `read_technical` surface every failure
  text (job error, stage event detail, transfer error, preview error and trace, health build
  error) is redacted at read time; the redaction matches any parameter or field whose name ends in
  `key`, `token`, `secret`, `password`, `signature` or `credential` (query, JSON or `key: value`)
  and `Bearer` / `Basic` values.
- **The collection list never calls a collection ready without a probe**: after every committed blob
  write (create, PATCH, pipeline edit, restore, snippet, import) the app probes the collection in the
  background (capped at 60 s, one at a time per collection, never failing the write), and each
  on-demand `GET /collections/{id}/health` also records its result. The row keeps the last outcome
  (`reachable`, `degraded`, `down`), its date and a fingerprint of the probed blobs (column
  `collection.health_probe`), never a provider message or an address, and the list serves it as the
  additive `health.probe` (`null` = never probed). `health.verdict` keeps its released structural
  values, because released SDKs (0.31.x) parse it as a closed enum: new reachability states there
  would make their `collections.list()` fail. The SDK's list enums now parse an unknown value as
  `UNKNOWN`, so a later addition does not break clients.
- **A starting model server is waited for, within a bound, instead of failing the job**: a sidecar
  parser, `ocr.paddle` or bge_server call that is refused or answered 503 + `Retry-After` polls
  `/health` (never faster than once a second) until a 200, at most `cold_start_wait_seconds` (per
  collection, 300 s by default, at most 3600) and at most once per node run, because a cold start
  takes minutes and the transient retry gave up after about 3 s. The worker's preflight waits for a
  server answering "loading" rather than failing the job (this narrows the 02/12 preflight decision);
  a refused connection, a failed build or rejected credentials still fail at once, and the on-demand
  collection health and the search query path never wait. The run keeps one deadline: the preflight
  wait comes out of the job's timeout and the engine gets the rest, so the reaper and arq never kill
  a job the engine would have timed out cleanly ([architecture.md](architecture.md)).

## 02/12/2026

- **A model server opens its port before its model is built**: the model loads in the background,
  `GET /health` answers at once and details the build (`load`: phase and duration; `components`:
  each part pending, loading, ready, failed or lazy), and the work routes answer 503 + `Retry-After`
  until it succeeded. A failed build is logged with its cause, then the process exits with code 1,
  because Docker restarts a container that exits, never one that is only unhealthy. A caller used to
  see a refused connection for the minutes of a cold start ([architecture.md](architecture.md),
  `src/model_server_core/README.md`).
- **The preflight of a node that calls a model server requires a 200 on `/health`**
  (`EndpointReachability.check_ready`: the pp_structure, dots_ocr, mineru and paddleocr_vl parsers,
  ocr.paddle, the bge_server embedder and the cross-encoder reranker): their port is open while the
  model builds, so a 503 ("loading", "unhealthy") fails the job before any spend, as the refused
  connection did; gotenberg and the hosted providers keep "any answer is reachable".
- **Retrieval quality is checked on demand, against the whole stack on a GitHub runner**:
  `retrieval-quality.yml` (manual only) stands the dev-cpu stack up with a pinned, checksum-verified
  Compose v5.6.1 and authentication on, then runs the retrieval gate, the conversion corpus and an MCP
  journey; its baseline is seeded from the first green run, because the all-zero placeholder could not
  catch a regression (#362, #363).
- **An unreleased commit is tried through `preview-<sha7>` images**: a manual workflow pushes them to
  GHCR after the gate, never `:latest`, the SDK, a tag or a GitHub release, so a commit can be run
  before a release without publishing anything (#360, [deployment.md](deployment.md)).
- **Dependencies return to the deployed release's versions (v0.31.3)**: the model servers to fastapi
  0.141 (#356), the SQL stack to SQLAlchemy 2.0 and asyncpg 0.31 (#357), the API, LLM and PDF clients
  (#359) and the frontend to React 18 and Vite 6 (#358), so the code matches the deployed release until
  a release is proven end to end; security fixes are kept, and the holds are in
  [dependencies.md](dependencies.md).
- **A held line still takes its security patches**: dnspython and opentelemetry-api move for their open
  advisories (#361).

## 16/11/2026

- **Dependabot version updates are disabled; dependencies move by hand behind the live conversion
  smoke**: the entries and their holds stay so security updates can still fire (#351,
  [dependencies.md](dependencies.md)).
- **The four model servers share `src/model_server_core`**: one torch-free skeleton (config, facade,
  lifespan, `/health`, typed 500 with a correlation id, guards) instead of four copies (#320, #335–#338,
  [architecture.md](architecture.md) §2).
- **Frontend imports flow `features` → `shell` → `components` → `hooks`, and navigation goes through a
  typed route table and `useNavigate()`**: no prop drilling of `onNavigate`, each rule guarded by a
  structure test (#340, #342).

## 15/11/2026

- **Structural ratchets guard the architecture**: node purity, layers, file size and canonical IR
  become tests whose allowlists only shrink (#316, [architecture.md](architecture.md) §6).
- **The SDK's sync client is generated from the async one**: one source for both, public surface
  unchanged (#314).

## 14/11/2026

- **`RUNTIME_CONFIG` is read only at entry points and composition roots**: a ratchet records the reads
  still elsewhere (#303).
- **The worker reaches S3 through the façades only**: no direct store client in the worker (#313).
