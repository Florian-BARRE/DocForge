# Contributing to DocForge

Thanks for your interest! This is a monorepo of eight standalone [uv](https://docs.astral.sh/uv/)
projects, each with its own `pyproject.toml` / `uv.lock` and its own quality gate:

| Package | What it is | Gate |
|---|---|---|
| `src/docforge` | The platform — FastAPI API + React frontend + arq worker + the graph engine | ruff format · ruff · pytest |
| `src/docforge_sdk` | The published typed client (`docforge-sdk` on PyPI) | ruff format · ruff · mypy --strict · pytest |
| `src/mcp` | The MCP server (thin `docforge-sdk` client) | ruff format · ruff · mypy · pytest |
| `src/bge_server` | Local BGE-M3 embed/rerank host | ruff format · ruff · mypy · pytest |
| `src/paddle_server` | Optional PP-StructureV3 layout-parsing sidecar (PaddleX host) | ruff format · ruff · mypy · pytest |
| `src/mineru_server` | GPU-only MinerU2.5-Pro VLM layout-parsing sidecar | ruff format · ruff · mypy · pytest |
| `src/dots_ocr_server` | GPU-only dots.ocr layout-parsing sidecar | ruff format · ruff · mypy · pytest |
| `src/model_server_core` | The torch-free library the four model servers build on | ruff format · ruff · mypy (strict) · pytest |

Every project's gate job first runs `uv lock --check`: a `pyproject.toml` that moved without a relock fails.
## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python 3.12).
- Docker + docker compose (only needed to run the live stack, not for unit tests).

## Working on a package

Each package is self-contained — `cd` into it and use uv:

```bash
cd src/docforge_sdk          # (or any project of the table above)
uv lock --check              # the lock matches pyproject.toml
uv sync --frozen             # install locked deps
uv run ruff format .         # auto-format
uv run ruff check .          # lint
uv run mypy .                # type-check (sdk uses: mypy --strict docforge_sdk)
uv run pytest -q             # unit tests (docforge: pytest tests/units)
```

Unit suites are **fully mocked / serviceless** — no database, Qdrant or S3 needed. (The `docforge`
suite reads app config, so CI materializes a placeholder `.env` from the template; locally you already
have one.) The SDK's live tests are opt-in: `uv run pytest -m live` needs a running API.

## The CI gate

Every push and PR runs the reusable gate in [`.github/workflows/gate.yml`](.github/workflows/gate.yml):
**format → lint → type-check → unit tests** for every package, plus the **frontend build** and an
**SDK↔backend OpenAPI coherence check**. A change is merged only once the whole gate is green and
the change is reviewed — a maintainers' rule, not a GitHub branch protection (the repository has
none) — and the **same gate must pass before the SDK publishes**
([`release-sdk.yml`](.github/workflows/release-sdk.yml) runs it first).

Run the essentials locally before opening a PR:

```bash
# from each package you touched:
uv run ruff format --check . && uv run ruff check . && uv run pytest -q
```

### Paths only the maintainer merges

A pull request that touches any of these paths is merged by the repository owner, never by another
contributor or an agent, even when the gate is green:

- `.github/workflows/**` (CI and release workflows)
- `.github/dependabot.yml`
- `scripts/set_version.sh`
- `src/docforge/shared/migrations/**` (database migrations)
- `compose/compose.prod-*.yml` (production compose files)
- `.gitleaks.toml`

## Keeping the SDK in sync with the API (important)

The `docforge-sdk` models are hand-written and mirror the backend's OpenAPI schema. If you change a
backend router model in `src/docforge/app/backend/routers/**/models.py`, you **must** keep the SDK
coherent or CI's `sdk-parity` job goes red:

1. Regenerate the snapshot:
   ```bash
   cd src/docforge
   uv run python app/scripts/dump_openapi.py > ../docforge_sdk/tests/openapi_snapshot.json
   ```
2. Update the matching model(s) in `src/docforge_sdk/docforge_sdk/models/` and, if the change adds an
   endpoint, its resource method and the MCP tool. Write the resource method **once**, in the async
   module (`resources/<name>/async_<name>.py`): the sync twin (`sync_<name>.py`) and
   `_transport_sync.py` are generated from the async source, never edited by hand. Regenerate them
   with `cd src/docforge_sdk && uv run python scripts/generate_sync.py` (a drift test fails when a
   committed sync file differs from the generator output). A value added to an enum the API serves
   goes into the SDK enum too (`sdk-parity` compares enum values through
   `src/docforge_sdk/tests/enum_parity_map.py`), and the SDK releases with it: an SDK already
   installed fails to parse the new value unless its enum is tolerant (`TolerantStrEnum`, an unknown
   value parsed as `UNKNOWN`), as the document-status and health enums are.
3. `cd src/docforge_sdk && uv run pytest -q -m "not live"` (and `-m live` against a running stack if you can).

## Commit & PR conventions

- **Conventional-commit-style** messages: `feat(sdk): …`, `fix(mcp): …`, `docs: …`, `ci: …`, `refactor: …`.
- Keep PRs focused; make sure the gate is green.
- English for code, comments, docstrings and commit messages.
- Style: Google-style docstrings, type hints everywhere, small cohesive functions — see the code around
  what you're editing and match it.

## Releasing the SDK

The SDK publishes to PyPI via **Trusted Publishing** on a version tag:

```bash
# bump src/docforge_sdk/docforge_sdk/_version.py, commit, then:
git tag sdk-v0.2.0 && git push origin sdk-v0.2.0
```

The tag runs the full gate first; only if green does `publish` build the wheel/sdist and upload via OIDC
(a guard step fails the run if the tag version ≠ `_version.py`). Maintainers configure the PyPI trusted
publisher once (owner/repo/workflow `release-sdk.yml`/environment `pypi`).

## Reporting issues

Open an issue with steps to reproduce, the DocForge version, and relevant logs. Security-sensitive
reports: please disclose privately rather than in a public issue.
