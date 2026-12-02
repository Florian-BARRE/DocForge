# DocForge — rules for coding agents

Read by every agent session (Claude Code through `CLAUDE.md`, Codex directly). Project-specific
facts only.

## Checks (the CI gate)

The gate is `.github/workflows/gate.yml`, run by `ci.yml` on every pull request (with its `secrets`
job: no tracked secret file, gitleaks on the pull request's commits). Before pushing, run its
commands for each project you touched, from that project's directory:

| Project | Commands |
|---|---|
| `src/docforge` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run pytest tests/units -q --cov=app --cov=worker --cov=shared --cov-report=term-missing`; `uv run python -m pytest tests/rag_eval -q -m "not live"` |
| `src/docforge_sdk` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run mypy --strict docforge_sdk`; `uv run pytest -q -m "not live"` |
| `src/mcp` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run mypy .`; `uv run pytest -q` |
| `src/bge_server`, `src/paddle_server` | `uv sync --frozen --extra cpu`; then `uv run --no-sync` with `ruff format --check .`, `ruff check .`, `mypy .`, `pytest -q` |
| `src/mineru_server`, `src/dots_ocr_server` | `uv sync --frozen`; then `uv run --frozen` with `ruff format --check .`, `ruff check .`, `mypy .`, `pytest -q` |
| `src/docforge/app/frontend` | `npm ci`; `npm run lint`; `npx tsc --noEmit`; `npm run test`; `npm run build` |
| SDK parity (`sdk-parity` job) | from `src/docforge`: `uv run python app/scripts/dump_openapi.py > /tmp/current_openapi.json`; then from `src/docforge_sdk`: `uv run python tests/check_schema_drift.py /tmp/current_openapi.json` |

Manual, never on a pull request: `retrieval-quality.yml` (workflow_dispatch) builds the whole dev-cpu
stack on a GitHub runner and runs the retrieval gate, the conversion corpus and an MCP journey against
it; only florian dispatches it. Left to the CI: `db-tests` (`tests/db`, `-m db`, a real Postgres) and `docker-build` (the seven CPU
images, no push). Not in the gate yet, run by hand: `uv lock --check` in each project whose
`pyproject.toml` or `uv.lock` moved, and the same commands as `src/mineru_server` in
`src/model_server_core` when you touch it.

## General

- Code, comments, commit messages and pull request text in English.
- Commits: `type(scope): summary` (feat, fix, docs, test, refactor, chore, ci).
- Never commit secrets: `.env` files stay local; `.env.example` lists the variables.

## What it is

A document intelligence platform: any document (PDF, Office, images…) becomes a canonical
intermediate representation (IR), is enriched, chunked, embedded (BGE-M3, Qdrant) and served through
hybrid search — behind a REST API, a typed Python SDK (`docforge-sdk` on PyPI) and an MCP server.
Production runs the published GHCR images with `compose/compose.prod-cpu.yml` (`docs/deployment.md`).
Public repository.

## Layout

- `src/docforge/` — the product (one uv project): `app/` (FastAPI backend + React/Vite frontend in
  `app/frontend/`), `worker/` (arq worker), `shared/libs/` (pure graph engine, IR models, `Database`
  façade), `tests/` (`units`, `db`, `live`, `rag_eval`), `PIPELINE.md` (living pipeline reference).
- `src/docforge_sdk/` (published client), `src/mcp/` (MCP server over the SDK), `src/bge_server/`,
  `src/paddle_server/`, `src/mineru_server/`, `src/dots_ocr_server/` (model hosts),
  `src/model_server_core/` (the model-free skeleton the four model hosts share). Each is its own uv
  project with its own `uv.lock`; the four hosts depend on the core as a path dependency, like `mcp`
  does on `docforge_sdk`.
- `compose/` — compose scenarios and overlays, indexed in `compose/README.md`.
- `services/` — per-service config: gitignored `.env` files next to committed `.env.example` templates.
- `docs/` — product docs, indexed in `docs/README.md` (`docs/archive/` is frozen legacy prose);
  `docs/architecture.md` is the reference for the engine, storage and quality gates.

## Code conventions (not enforced by the linters)

- Python modules open with a `# ====== Code Summary ======` comment block, then import sections in
  this order: `# ====== Standard Library Imports ======`, `# ====== Third-Party Library Imports ======`,
  `# ====== Internal Project Imports ======`, `# ====== Local Project Imports ======` (relative
  imports). Match the file you edit.
- Google-style docstrings and type hints (`src/docforge` has no mypy).
- Object-oriented by default: classes, abstract classes for contracts, inheritance for variants,
  composition through the constructor; a free function is a justified exception. Where a language has
  no classes (Bash, SQL, YAML), write reusable library bricks, never simulated objects. Match the
  paradigm already in place in the area you edit.
- Families are SYMMETRIC: the units of a family are laid out identically. The four model servers sit
  on `src/model_server_core` (`docs/architecture.md` §2); the SDK's sync modules are generated from
  their async twins by `src/docforge_sdk/scripts/generate_sync.py` (never edited by hand).
- Thin entry points, injected configuration: only an entry point or composition root reads the
  process config (`RUNTIME_CONFIG`); every other module receives its settings as parameters.
- One short facade per package or layer, collaborators behind it: the `Database` façade over the
  stores, which routers and worker jobs use instead of a store client.
- Explicit contracts and data: an abstract class or typed model per family, enums for closed sets,
  named constants. Fail fast with a named error and a precise cause; a catch-all only at a boundary,
  and it logs. One logger per unit (`loggerplusplus`), narrated as `START`/`END` with key=value, no
  debugging `print`, no secret in a log.
- One unit, one responsibility, at most 400 lines per file (Python, TypeScript and TSX).

## Structural ratchets (anti-drift)

Mechanical tests that forbid a regression; their allowlists hold today's accepted exceptions and only
shrink: lower or drop an entry when you fix one, never add one without a deliberate decision. Python,
under `src/docforge/tests/units/coherence/`:

- `test_node_purity_ratchet.py`: no store, process-env or global-config use in a pipeline node (its
  `_ALLOWED` set is empty).
- `test_layer_ratchet.py`: routers reach the stores through the façade only, the app and the worker
  never import each other, `shared/` never imports either (`_ROUTER_STORE_EDGES` lists three
  exceptions). `characterization/pipelines/test_import_graph.py` pins the edges inside `shared/libs`.
- `test_config_reads_ratchet.py`: `RUNTIME_CONFIG` reads per file, ceilings in
  `config_reads_allowlist.json`.
- `test_file_size_ratchet.py`: the 400-line budget, ceilings in `file_size_allowlist.json`.
- `test_ir_canonical_ratchet.py`: the IR classes are defined once, only the explorer endpoint calls the
  view generators, no new stored-view column.

Frontend, under `src/docforge/app/frontend/src/`: `layering.structure.test.ts` (imports flow
`features` → `shell` → `components` → `hooks`/`utils`/`api`, never to the left) and
`navigation.structure.test.ts` (navigation through `useNavigate()`; the `onNavigate` prop only in its
allowlisted route-table files), with `routes.test.tsx` covering the route table.

## Invariants

- The IR is canonical; Markdown/PDF/HTML are generated views (`README.md`).
- Pipeline nodes are pure: `Config` + Consume → Produce, no DB/S3 I/O; persistence happens in the
  worker through the façades (`docs/architecture.md` §3, §4).
- Provider URLs and secrets live per collection in the DB, never in `.env` (`docs/architecture.md` §4).
- Blob validation checks topology and config shape, not connectivity (`docs/architecture.md` §3).

## If you change X, also change Y

| Change | Also | Enforced by |
|---|---|---|
| a backend router model (`src/docforge/app/backend/routers/**/models.py`) | the OpenAPI snapshot and the SDK models (and the MCP tool for a new endpoint), steps in `CONTRIBUTING.md` | `sdk-parity` check |
| an ingest node kind | `src/docforge/PIPELINE.md` | `test_doc_coherence.py` |
| an API route | `docs/rest-api.md` | `test_doc_coherence.py` |
| an env var of the app or worker config | `docs/configuration.md` | `test_doc_coherence.py` |
| a repo path named in backticks in the top-level docs | the doc (the path must exist) | `test_doc_coherence.py` |
| a compose file | keep the `compose.*.yml` name; run `make config-check-all` (Docker, not in the CI gate) | `test_doc_coherence.py` |
| a model server's structure (`src/bge_server`, `src/paddle_server`, `src/mineru_server`, `src/dots_ocr_server`) or the `src/model_server_core` contract | the four servers stay SYMMETRIC (config, `<Name>Server(ModelServer)`, thin entrypoint, `ModelService`, Dockerfile, `uv.lock` path dependency), `docs/architecture.md` §2 | review |
| a ratchet allowlist (`config_reads_allowlist.json`, `file_size_allowlist.json`, a `_ALLOWED` set) | only lower or drop an entry, with the code change that earns it | the ratchet's own test |
| the version | `scripts/set_version.sh X.Y.Z` (docforge, mcp and SDK in lockstep; bge and paddle version on their own) | `test_version_alignment.py` |

These tests live under `src/docforge/tests/units/` (`coherence/` for the first ones).

## Public repository: never

- No internal dev-process notes tracked: `AUDIT-REMEDIATION.md`, `docs/rpi/`, the UI-screenshot tooling,
  `docs/archive/agent-memory-legacy/` and `.mcp.json` stay gitignored; `test_no_internal_artifacts_leak.py`
  fails the gate otherwise. `AGENTS.md` and `CLAUDE.md` (which includes it) are tracked; local agent
  settings (`.claude/`, `.codex/`) are not.
- gitleaks scans the commits (`.gitleaks.toml`: test dirs and `docs/rest-api.md` allowlisted); mark a
  deliberate fake secret elsewhere with an inline `# gitleaks:allow` comment.
- Never push a `v*` or `sdk-v*` tag: a tag publishes the images (GHCR) and the SDK (PyPI) through
  `release-sdk.yml`.

## Merging

A pull request merges once the CI is green (`gh pr checks <n>`: `main` has no branch protection, so
nothing blocks in your place) and it is reviewed. A pull request touching one of these paths goes to
florian, who merges it (the same list is in `CONTRIBUTING.md`):

- `.github/workflows/**`
- `.github/dependabot.yml`
- `scripts/set_version.sh`
- `src/docforge/shared/migrations/**`
- `compose/compose.prod-*.yml`
- `.gitleaks.toml`

## Pitfalls

- `src/bge_server`, `src/paddle_server`: sync with `--extra cpu`, then `uv run --no-sync`, or uv
  re-resolves torch/paddle to the multi-GB CUDA build.
- `tests/rag_eval` runs as `python -m pytest` (it imports `tests.rag_eval.*`; `tests/` has no `__init__`).
- `tests/db` (`-m db`) needs a real Postgres (`TEST_POSTGRES_*`): only the CI's `db-tests` job runs it.
- The `src/docforge` suite reads `services/docforge/.env` at import: without a local one, copy
  `services/docforge/.env.example` there first, as the CI does (placeholder config, nothing is dialed).
- `services/docforge/s3_config.json` must be mode 644 (rootless Docker cannot read a 600 file in a
  private checkout): otherwise seaweedfs's S3 dies with "permission denied" and the app fails at startup.

## Release and publication (florian's, untouched by agents)

- `.github/workflows/release-sdk.yml` runs on a pushed tag: `v*` runs the gate, then publishes the SDK
  (`docforge-sdk` on PyPI, Trusted Publishing through OIDC in the `pypi` environment) and the GHCR images
  (`GITHUB_TOKEN` with `packages: write`), then scans the images; `sdk-v*` publishes the SDK only.
- The version moves with `scripts/set_version.sh X.Y.Z`. Agents never push a `v*`/`sdk-v*` tag and never
  change the release workflow without florian.
- No `pull_request_target` workflow and no stored secret: the workflows use only `GITHUB_TOKEN`.
- Dependabot (`.github/dependabot.yml`): version updates are disabled (`open-pull-requests-limit: 0` on every
  entry); dependencies move by hand, behind the live conversion smoke, per `docs/dependencies.md`
  (the holds are documented there); a major still merges only with florian's go. Security updates are meant to stay
  on (public repo, published SDK) but they depend on the repo-level Dependabot security-updates setting
  (Settings → Code security), not on `dependabot.yml`: as of 2026-11-16 it is DISABLED
  (`gh api repos/Florian-BARRE/DocForge/automated-security-fixes`), so no security PR is opened until
  florian enables it.
