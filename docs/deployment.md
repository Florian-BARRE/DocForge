# Deployment

This guide covers running DocForge beyond local dev. For the exhaustive pre-go-live runbook, see
**[PROD-HARDENING.md](PROD-HARDENING.md)**; for sizing/resources see
**[deployment-resources.md](deployment-resources.md)**.

## Production vs dev compose

DocForge's compose files live under [`compose/`](../compose/README.md) — a base file, overlays,
and four ready-made scenario files, layered via `include:`. The repo-root `docker-compose.yml` is
a thin `include: [compose/compose.prod-cpu.yml]`, so a bare `docker compose --profile full up -d` at the
repo root is still the production default.

| File | Role |
|---|---|
| `compose/compose.base.yml` | ALL services + volumes + network. Never used alone — always via one of the scenario files below. Baked images, data-plane ports **not** published (postgres/redis/qdrant/seaweedfs stay internal to `docforge_net`). |
| `compose/compose.prod-cpu.yml` | **This is production** (the default). `compose.base.yml` alone — CPU is the base variant, no separate CPU overlay exists. |
| `compose/compose.prod-gpu.yml` | Production on a GPU host — `compose.base.yml` + `overlays/compose.gpu.yml`. |
| `compose/compose.dev-cpu.yml` | Local dev — `compose.base.yml` + `overlays/compose.dev.yml` (hot reload + publishes the store ports to `localhost` for inspection). |
| `compose/compose.dev-gpu.yml` | Local dev on a GPU-equipped machine. |
| `compose/overlays/compose.proxy.yml` | **Optional add-on** (layered with an extra `-f`, never baked into a scenario file) — opt-in Caddy TLS front door (auto-HTTPS) for hosts with no proxy/LB already terminating TLS. Off by default; see [PROD-HARDENING.md §8](PROD-HARDENING.md#8-optional-tls-reverse-proxy). |
| `compose/overlays/compose.telemetry.yml` | **Optional add-on** — Prometheus + Loki + Alloy + Grafana. See [compose/README.md](../compose/README.md#the-telemetry-stack). |

See [compose/README.md](../compose/README.md) for the full usage matrix, the Makefile targets,
and the `include:` merge-order gotcha (why overlays are listed *before* `compose.base.yml` in each
scenario file).

**Production start** (no dev overlay):

```bash
docker compose --profile full up -d
docker compose exec docforge_app \
  sh -c 'alembic -c /app/shared/alembic.ini upgrade head'
```

`--profile full` is mandatory (app/worker/frontend live under it). Only the API — and optionally the
MCP — should be published to the outside; keep the data-plane services internal.

## Go-live checklist

1. **Secrets.** Replace every placeholder in `services/*/.env`, `postgres.env`, `s3_config.json`:
   - `AUTH_ROOT_TOKEN` (strong, rotated), Postgres password (matched in `POSTGRES_DSN` **and**
     `postgres.env`), S3 access/secret.
   - If running the MCP, set `services/mcp/.env`'s `DOCFORGE_API_TOKEN` (its stdio-only fallback —
     never the HTTP path) to a **non-root, narrowly-scoped** DocForge API key, or leave it empty.
     There is no `MCP_AUTH_TOKEN` to set: the MCP has no auth of its own, see the
     [MCP guide](mcp.md#access-control).
   - `POSTGRES_DSN` can also be driven from a shell/`.env` `POSTGRES_DSN` — the compose default is only a
     fallback (`${POSTGRES_DSN:-...}`).
2. **Turn auth ON.** Set `AUTH_ENABLED=true` + a strong `AUTH_ROOT_TOKEN`, then **recreate** the app
   container (a restart does not reload env). The root token is provisioned idempotently at startup as
   the root full-access key; issue narrower, scoped keys for real clients (see the
   [REST](rest-api.md) / [SDK](python-sdk.md) key-management sections). Scalar docs + `/openapi.json`
   stay public by design.
3. **`FASTAPI_DEBUG_MODE=false`** — `true` leaks tracebacks to clients.
4. **CORS** — set `FASTAPI_CORS_ALLOWED_ORIGINS` to your real front-end origins.
5. **Data-plane ports closed** — verify with `docker compose -f compose/compose.prod-cpu.yml config` that
   postgres/redis/qdrant/seaweedfs have no `ports:` mapping.
6. **Persistence** — the named volumes (postgres data, Qdrant, SeaweedFS, the `bge_server` HF model
   cache) are where your data lives; back them up.
7. **Provider preflight** — on by default (`WORKER_PREFLIGHT_ENABLED=true`): every provider node is
   probed for reachability before the first spend, so a wrong/unreachable endpoint fails the job fast
   with a clear per-node message. The stock pipeline ships its provider-hosted stages OFF, so only
   real in-stack nodes are probed out-of-box; set `false` to skip the checks entirely.

## GPU

The `bge_server`, `paddle_server`, and the worker's docling stage can use a GPU. Use the
`prod-gpu` scenario — it pulls the published `-gpu` image tags and grants the NVIDIA device to
all three:

```bash
docker compose -f compose/compose.prod-gpu.yml --profile full up -d
# then in services/bge_server/.env:  BGE_DEVICE=cuda   (BGE_FP16=true is gated to CUDA)
```

A GPU host needs the NVIDIA Container Toolkit. See [compose/README.md](../compose/README.md) for
the full scenario matrix, and `compose/overlays/compose.gpu.yml` for the resource `reservations:`.

In the worker, the device of the docling stage follows what the parse subprocess sees: with a usable
CUDA GPU (the `-gpu` image, the device granted), the layout, table and granite VLM models run on
`cuda` and docling's OCR runs on the GPU too, through RapidOCR's **torch** backend (the image's CUDA
12.6 torch: the PyPI `onnxruntime-gpu` targets CUDA 13, which dropped the V100). Without one,
everything runs on the CPU with the onnxruntime OCR, as before. The torch OCR's weights (~31 MB,
from RapidOCR's model host) are baked into the `-gpu` image at build time
(`worker/scripts/prefetch_gpu_ocr.py`), so a parse downloads nothing and its time limit covers the
document only; if the GPU OCR still cannot start (a CUDA error), the subprocess logs a warning and
keeps the OCR on the CPU. To check a deployment, read the worker log:

- at startup, `Docling devices planned: layout=cuda, table=cuda, vlm=cuda, ocr=rapidocr/torch on cuda
  (<GPU model>, torch 2.13.0+cu126)`, from the driver nodes and the torch build (torch is not loaded in
  the worker itself);
- at the first parse of each subprocess, `parse-subprocess pid=… | Docling devices (…): …`, what that
  subprocess really uses (or `Docling's pipeline with RapidOCR on cuda could not start (<cause>) … falling back to the
  CPU OCR`).

The figure-OCR node (`ocr`/`rapidocr`, the `rapidocr-onnxruntime` package) stays on the CPU.

## The MCP server (optional)

If you want AI clients to drive DocForge, run the MCP service. It has no auth of its own — it is a
pure pass-through that forwards each caller's own `Authorization: Bearer <docforge-api-key>`
upstream, and refuses (401) any request that doesn't carry one. **Port 10048 IS published in this
prod compose**, so front it with TLS on an untrusted network and set its stdio-only
`DOCFORGE_API_TOKEN` fallback to a non-root key (or leave it empty) — never a root/admin key. See
the [MCP guide](mcp.md#access-control) for the full model, transports, ports, and connecting a client.

## Releases (maintainer only)

A release is the maintainer's alone: contributors and agents never push a `v*` or `sdk-v*` tag and
never change the release workflow.

- `.github/workflows/release-sdk.yml` runs on a pushed tag. `v*` runs the gate, then publishes the SDK
  (`docforge-sdk` on PyPI, Trusted Publishing through OIDC in the `pypi` environment) and the GHCR
  images (`GITHUB_TOKEN` with `packages: write`), then scans the images; `sdk-v*` publishes the SDK only.
- The version moves with `scripts/set_version.sh X.Y.Z`: docforge, mcp and the SDK in lockstep, bge and
  paddle on their own versions (`test_version_alignment.py` checks it).
- No `pull_request_target` workflow and no stored secret: the workflows use only `GITHUB_TOKEN`.

## Trying an unpublished version (preview images)

To run a commit that is not released yet, the maintainer starts the manual workflow
`.github/workflows/preview-images.yml` (Actions → **preview-images** → **Run workflow**, pick the
branch). It runs the same gate as a release, then pushes the app, mcp, worker, bge-server and
paddle-server images (worker and model servers in `-cpu` and `-gpu`) tagged `preview-<sha7>`, where
`<sha7>` is the first seven characters of the branch's head commit. It never moves `:latest`, never
publishes the SDK and never creates a tag or a GitHub release.

Point a separate stack (its own database, bucket and queue, never the production one) at it with
`DOCFORGE_TAG=preview-<sha7>`. The mineru and dots-ocr sidecars are not part of a preview: leave their
opt-in profiles (`mineru`, `dots_ocr`) off. Old preview tags are deleted by hand from the GHCR package pages.

## Upgrades & migrations

Schema changes ship as Alembic migrations. On deploy, run
`alembic -c /app/shared/alembic.ini upgrade head` inside `docforge_app` (env.py runs async on asyncpg —
no psycopg2 in the runtime image). Migrations are additive and reviewed for zero-downtime where possible.

### The job queue across an upgrade

Redis runs without persistence: recreating `docforge_redis` (a new image, a host restart) empties the
arq queue, while the job rows stay `pending` in Postgres. Let the queue drain (`docforge_arq_queue_depth`
at 0) before an upgrade that recreates Redis. A queued job whose message is lost anyway (an emptied
queue, or a message older than `QUEUE_JOB_EXPIRES_SECONDS`) is failed by the worker's reaper as
`lost_from_queue` once it is older than `WORKER_REAP_STALE_SECONDS`: its locks are released and its
document is re-ingestable. Keep the reaper on (`WORKER_REAP_ENABLED=true`) outside debugging; with it
off, only a manual cancel releases a lost or orphaned job. The gauge counts only the messages due now: a
`waiting` job's deferred resume task (`docforge_jobs_waiting`) is not in it, and losing that task with
Redis is harmless, since the reaper's quota resumer queues a due waiting job again.

The lost-queued pass reads the queue with `ZCARD` and `ZRANGE` on `arq:queue`, then `STRLEN` (pipelined)
and `MGET` on the `arq:job:*` definitions, in chunks of 200, skipping any definition over 16 KiB. A
Redis that restricts commands (an ACL, a managed offering) must allow these four for the worker's user,
on top of what arq itself needs. A queue deeper than 50 000 members, or a Redis error, skips the pass
for that tick; the other reaper passes still run. The API reads the queue depth with `ZCOUNT` on `arq:queue` (every bulk
upload's admission and every `/metrics` scrape): its Redis user must be allowed `ZCOUNT` too. Refused,
both fail open with a warning in the API logs, and the bulk admission then stops refusing a saturated
queue.

A job parked `waiting` (its provider quota is exhausted) holds no queue message of its own while it
waits, only the deferred task that resumes it. No reaper pass fails it for its silence; the reaper's
last pass is its safety net: a waiting job due for two minutes whose resume task the queue no longer
carries is queued again (same snapshot of the queue, then arq's own enqueue), and a job still waiting
14 days after its first wait fails as `provider_quota_wait_expired`, its document re-ingestable. With
the reaper off, only the job's own deferred task resumes it. A job that waits on its quota
`WORKER_QUOTA_MAX_STALLED_WAITS` times in a row (default 5) without keeping a single new paid output
fails earlier, as `provider_quota_no_progress`. What a suspended run paid for is kept in the artifact
cache (`run_memo` rows, bounded by the cache GC), so leave `WORKER_CACHE_ENABLED` on where jobs wait.
Migration `d7a2c5e9f1b3` adds `job.wait_stalled` (one NOT NULL column with a constant default: no table
rewrite); its downgrade only drops it.
