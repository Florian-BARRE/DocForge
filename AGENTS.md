# DocForge — rules for coding agents

Read by every agent session (Claude Code through `CLAUDE.md`, Codex directly). Project-specific facts
only; the detail lives in `docs/` (map below). A document intelligence platform: any document (PDF,
Office, images…) becomes a canonical intermediate representation (IR), is enriched, chunked, embedded
(BGE-M3, Qdrant) and served through hybrid search, behind a REST API, a typed Python SDK (`docforge-sdk`
on PyPI) and an MCP server. Public repository. Production runs the published GHCR images with
`compose/compose.prod-cpu.yml` (`docs/deployment.md`).

## Checks (the CI gate)

The gate is `.github/workflows/gate.yml`, run by `ci.yml` on every pull request (with its `secrets` job:
no tracked secret file, gitleaks on the pull request's commits). Before pushing, run its commands for
each project you touched, from that project's directory:

| Project | Commands |
|---|---|
| `src/docforge` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run pytest tests/units -q --cov=app --cov=worker --cov=shared --cov-report=term-missing`; `uv run python -m pytest tests/rag_eval -q -m "not live"` |
| `src/docforge_sdk` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run mypy --strict docforge_sdk`; `uv run pytest -q -m "not live"` |
| `src/mcp` | `uv sync --frozen`; `uv run ruff format --check .`; `uv run ruff check .`; `uv run mypy .`; `uv run pytest -q` |
| `src/bge_server`, `src/paddle_server` | `uv sync --frozen --extra cpu`; then `uv run --no-sync` with `ruff format --check .`, `ruff check .`, `mypy .`, `pytest -q` |
| `src/mineru_server`, `src/dots_ocr_server` | `uv sync --frozen`; then `uv run --frozen` with `ruff format --check .`, `ruff check .`, `mypy .`, `pytest -q` |
| `src/model_server_core` | `uv sync --frozen`; then `uv run --frozen` with `ruff format --check .`, `ruff check .`, `mypy .` (its config: package and tests, strict), `pytest -q` |
| `src/docforge/app/frontend` | `npm ci`; `npm run lint`; `npx tsc --noEmit`; `npm run test`; `npm run build` |
| SDK parity (`sdk-parity` job) | from `src/docforge`: `uv run python app/scripts/dump_openapi.py > /tmp/current_openapi.json`; then from `src/docforge_sdk`: `uv run python tests/check_schema_drift.py /tmp/current_openapi.json` |

- The `src/docforge` suite reads `services/docforge/.env` at import: without a local one, copy
  `services/docforge/.env.example` there first, as the CI does (placeholder config, nothing is dialed).
- Every Python project's job also runs `uv lock --check` first: run it too when its `pyproject.toml` or
  `uv.lock` moved. The `src/docforge` coverage floor is `fail_under` in its `pyproject.toml`.
- Left to the CI: `db-tests` (`tests/db`, `-m db`, a real Postgres) and `docker-build` (the seven CPU
  images, no push). Manual, never on a pull request: `retrieval-quality.yml` (workflow_dispatch, the
  whole dev-cpu stack on a GitHub runner); only florian dispatches it.
- Traps of these commands: `docs/conventions.md` §3.

## General

- Code, comments, commit messages and pull request text in English.
- Commits: `type(scope): summary` (feat, fix, docs, test, refactor, chore, ci).
- Never commit secrets: `.env` files stay local; `.env.example` lists the variables.

## Map of the documents (indexed in `docs/README.md`)

- `docs/architecture.md`: layout (§2), the pure graph engine and its invariants (§3), storage, layers
  and façades (§4), quality gates and the structural ratchets with their allowlists (§6).
- `docs/conventions.md`: code conventions, the « if you change X, also change Y » table, check traps.
- `docs/dependencies.md`: how a dependency moves, the standing holds, the Dependabot settings.
- `docs/decisions.md`: the technical decisions, newest first. `docs/deployment.md`: deploy, releases.
- `CONTRIBUTING.md`: the SDK parity steps; `src/docforge/PIPELINE.md`: the pipeline; `compose/README.md`.

## Invariants and ratchets

- The IR is canonical; Markdown/PDF/HTML are generated views. Pipeline nodes are pure: `Config` +
  Consume → Produce, no DB/S3 I/O; persistence happens in the worker through the façades.
- Provider URLs and secrets live per collection in the DB, never in `.env`. Blob validation checks
  topology and config shape, not connectivity.
- Ratchet allowlists (`src/docforge/tests/units/coherence/`, frontend `*.structure.test.ts`) only
  shrink: lower or drop an entry with the code change that earns it, never add one without a deliberate
  decision. Max 400 lines per file. Never weaken a coherence test to get through.

## Public repository: never

- No internal dev-process notes tracked: `AUDIT-REMEDIATION.md`, `docs/rpi/`, the UI-screenshot tooling,
  `docs/archive/agent-memory-legacy/` and `.mcp.json` stay gitignored; `test_no_internal_artifacts_leak.py`
  fails the gate otherwise. `AGENTS.md` and `CLAUDE.md` (which includes it) are tracked; local agent
  settings (`.claude/`, `.codex/`) are not.
- gitleaks scans the commits (`.gitleaks.toml`: test dirs and `docs/rest-api.md` allowlisted); mark a
  deliberate fake secret elsewhere with an inline `# gitleaks:allow` comment.
- Never push a `v*` or `sdk-v*` tag: a tag publishes the images (GHCR) and the SDK (PyPI) through
  `release-sdk.yml`. Releases, the version and the release workflow are florian's (`docs/deployment.md`).

## Merging

A pull request merges once the CI is green (`gh pr checks <n>`: `main` has no branch protection, so
nothing blocks in your place) and it is reviewed. A pull request touching one of these paths goes to
florian, who merges it (the same list is in `CONTRIBUTING.md`):

- `.github/workflows/**`, `.github/dependabot.yml`, `scripts/set_version.sh`
- `src/docforge/shared/migrations/**`, `compose/compose.prod-*.yml`, `.gitleaks.toml`

Dependencies move by hand per `docs/dependencies.md`; a major merges only with florian's go.
