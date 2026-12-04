# DocForge — rules for coding agents

A document intelligence platform: any document (PDF, Office, images…) becomes a canonical intermediate
representation (IR), is enriched, chunked, embedded (BGE-M3, Qdrant) and served through hybrid search,
behind a REST API, a typed Python SDK (`docforge-sdk` on PyPI) and an MCP server. Public repository.
Production runs the GHCR images with `compose/compose.prod-cpu.yml` (`docs/deployment.md`).

<!-- ai-dev-kit:begin public - common block, public variant (no workplace reference), written by kit project check --fix --public from the kit's template; change the template, never this copy -->
## How work is done here

- **Memory, always**: before any work, load `workspace` and `brain-memory`, read the directives and recall this project's tag (given by the lead's
  spec, never written in this public repository).
  A worker retains nothing and reports what lasts to its lead; alone with the owner, retain it.
- **Writing code**: load `dev-cycle` (Developer part) and `coding-standards`.
- **Reviewing a merge request**: load `dev-cycle` (Reviewer part) and `coding-standards`.
- **Results and questions** go to whoever gave you the task.
- The project's own rules follow below: they add to the skills, they never repeat them.
<!-- ai-dev-kit:end -->

## Checks (the CI gate)

The gate is `.github/workflows/gate.yml` (`ci.yml`, every pull request). Before pushing, run its commands for each
project touched, from its directory; first read `docs/conventions.md` §3 (`.env`, `uv lock --check`, CI-only, traps).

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

## On-demand commands

A new worktree only gets the local env files (`orca.yaml`, `scripts/worktree.py`): start only what is needed.

- Install, per project, from its directory: the `uv sync` of the table above (`npm ci` for the frontend).
- Start: `docker compose -f compose/compose.dev-cpu.yml --profile full up -d --build`, then write
  `docforge` in `.worktree/compose` so the archive hook stops it. One stack per host (`compose/README.md`).
- Stop, before reporting: `docker compose -f compose/compose.dev-cpu.yml --profile full down`, then delete
  `.worktree/compose`.

## General

- Code, comments, commit messages and pull request text in English.
- Commits: `type(scope): summary` (feat, fix, docs, test, refactor, chore, ci). Max 400 lines per file.
- Before changing code, read `docs/conventions.md` §1 (code, pipeline and secret invariants) and §2 (X → Y).
- Ratchet allowlists (`src/docforge/tests/units/coherence/`, frontend `*.structure.test.ts`) only shrink:
  never add an entry without a deliberate decision, never weaken a coherence test to get through.

## Map of the documents (indexed in `docs/README.md`)

`docs/architecture.md` (layout, graph engine, layers, ratchets), `docs/conventions.md`, `docs/decisions.md`,
`docs/dependencies.md` (moves, holds, Dependabot), `docs/deployment.md` (deploy, releases), `compose/README.md`,
`CONTRIBUTING.md` (SDK parity), `src/docforge/PIPELINE.md`.

## Public repository: never

- Never commit secrets: `.env` files stay local; `.env.example` lists the variables.
- No internal dev-process notes tracked: `AUDIT-REMEDIATION.md`, `docs/rpi/`, the UI-screenshot tooling,
  `docs/archive/agent-memory-legacy/` and `.mcp.json` stay gitignored; `test_no_internal_artifacts_leak.py`
  fails the gate otherwise. `AGENTS.md` and `CLAUDE.md` are tracked; `.claude/` and `.codex/` are not.
- gitleaks scans the commits (`.gitleaks.toml`: test dirs and `docs/rest-api.md` allowlisted); mark a
  deliberate fake secret elsewhere with an inline `# gitleaks:allow` comment.
- Never push a `v*` or `sdk-v*` tag: a tag publishes the images (GHCR) and the SDK (PyPI) through
  `release-sdk.yml`. Releases, the version and the release workflow are florian's (`docs/deployment.md`).

## Merging

A pull request merges once the CI is green (`gh pr checks <n>`: `main` has no branch protection, so nothing
blocks in your place) and it is reviewed. One touching these paths goes to florian, who merges it (same list in
`CONTRIBUTING.md`):

- `.github/workflows/**`, `.github/dependabot.yml`, `scripts/set_version.sh`
- `src/docforge/shared/migrations/**`, `compose/compose.prod-*.yml`, `.gitleaks.toml`

Dependencies move by hand per `docs/dependencies.md`; a major merges only with florian's go.
