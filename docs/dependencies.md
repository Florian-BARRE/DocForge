# Dependencies

How DocForge's dependencies move, and the versions held back on purpose. Each package under `src/` is
its own uv project with its own `uv.lock`; the frontend has its `package-lock.json`.

## How a dependency moves

Dependabot **version updates are disabled** (`open-pull-requests-limit: 0` on every entry of
`.github/dependabot.yml`): dependencies move by hand, behind the live conversion smoke. The entries
and their `ignore:` holds stay, so the ecosystems remain registered and Dependabot **security**
updates can still fire (they depend on the repository's Dependabot security-updates setting, not on
`dependabot.yml`). They are meant to stay on (public repository, published SDK), but as of 2026-11-16
that setting is **disabled** (check with `gh api repos/Florian-BARRE/DocForge/automated-security-fixes`),
so no security pull request is opened until the maintainer enables it in Settings → Code security.
A major still merges only with the maintainer's go.

The rule: **break nothing, docling least of all.**

- **One pull request per lock file or ecosystem** (`src/docforge`, `src/docforge_sdk`, `src/mcp`,
  `src/bge_server`, `src/paddle_server`, `src/mineru_server`, `src/dots_ocr_server`,
  `src/model_server_core`, the frontend, the workflows, the compose files), titled
  `chore(deps): <what moves>`.
- **Relock, never edit a `uv.lock` by hand.** From the project's directory:
  - only some packages: `uv lock --upgrade-package <name> [--upgrade-package <name> ...]` moves exactly
    those and what they need; check that `git diff -- uv.lock` shows only the intended versions;
  - put a package back at `main`'s version after a broader relock: `uv lock -P <name>==<version>`.
- `src/bge_server` and `src/paddle_server`: `uv sync --extra cpu`, then `uv run --no-sync`, or uv
  re-resolves torch/paddle to the multi-GB CUDA build.
- **Verify**: `uv lock --check` in each relocked project, the project's checks (`CONTRIBUTING.md`),
  and, when `src/docforge`'s own dependencies move (FastAPI, pydantic, the parsers...), a smoke ingest
  on a real document. A compose or Dockerfile pin moving: `make config-check-all` (needs Docker).
  Frontend: `npm ci` and `npm run build` in `src/docforge/app/frontend`.
- **`openai` or `langchain-openai` moving**: the openai SDK owns the retries of the chat nodes, so
  `src/docforge/tests/units/characterization/pipelines/goldens/llm_refusal.json` (requests sent,
  pauses, raised error per refusal) shows any change in how a 429, a Retry-After or a refused
  connection is handled; a drift is reviewed and explained in the pull request, never regenerated
  blindly. `httpx2`, the openai SDK's HTTP client, is declared in `src/docforge/pyproject.toml`
  because `client_pool.py` imports it (`tests/units/test_declared_dependencies.py`): it moves with
  `openai`, and an `openai` that leaves it needs `client_pool.py`'s connect errors changed first.
- **uv in CI** is one exact release, `UV_VERSION` in the workflow-level `env:` of every workflow
  that installs it (`gate.yml`, `release-sdk.yml`, `retrieval-quality.yml`), passed to each
  `astral-sh/setup-uv` step as `version`: a new uv release cannot change what `uv lock --check`
  accepts between two runs. It moves by hand, in a `ci` pull request (a workflow path: the maintainer
  merges): the same value in every workflow, and the gate green with it, `uv lock --check` included.
  `test_uv_version_pin.py` checks the steps and that the values match. The uv of the Docker build
  stages (`ghcr.io/astral-sh/uv:<version>-...`) is a separate pin, moved with the images.
- **The docling family** (`docling`, `docling-slim`, `docling-core`, `docling-parse`,
  `docling-ibm-models`) moves only in its own pull request, with a before/after conversion check of
  reference documents; the description says what changes in the conversion output and whether a
  reparse is needed. The maintainer merges it.
- **A major** (or a minimum-floor raise with breaking potential) waits for the maintainer's go, then
  lands as its own pull request with its proofs: docling family unchanged, a reference document
  converted identically, an ingest smoke, the synthetic retrieval gate unchanged.

## Standing holds

| Hold | Where | Why | Lift when |
|---|---|---|---|
| docling family (`docling`, `-slim`, `-core`, `-parse`, `-ibm-models`) | `src/docforge`, `exclude-patterns` of its Dependabot group | every bump needs a before/after conversion check | never with other packages: its own pull request |
| `docling` / `docling-slim` `>=2.149` | `src/docforge`, `ignore` in `dependabot.yml` | `docling-slim` >=2.149 decodes Markdown char-refs strictly: the converted text changes, so it needs a `CACHE_VERSION` bump and a corpus reparse (`docling-core` has its own numbering, locked at 2.106.x: no version hold) | the corpus reparse is accepted |
| `docling-parse` `>=7.26` | `src/docforge`, `ignore` in `dependabot.yml` | OCR output change: glued words on RGB scans | the corpus reparse is accepted |
| `rapidocr` on 3.9.x | `src/docforge/uv.lock` only (a transitive of docling: no pin in `pyproject.toml`, no `ignore`, so a relock that is not targeted would move it) | 3.10 needs `opencv-python-headless` while `rapidocr-onnxruntime` pulls `opencv-python`: both write the same `cv2` package | one opencv distribution is left |
| `transformers` `>=5` (and `huggingface-hub` `>=1` in `bge_server`) | `src/docforge`, `src/bge_server`, `ignore` in `dependabot.yml` | 5.x breaks docling's `AutoProcessor` and `FlagReranker` (`prepare_for_model`); the 4.x line keeps open advisories (model loading, `Trainer`, `save_pretrained`, remote generation code) fixed only in 5.x, accepted because DocForge's code loads only the models its configuration names, never trains and never calls `save_pretrained` | docling, then FlagEmbedding, support 5 |
| `transformers` below 4.57 in `dots_ocr_server` | `src/dots_ocr_server/pyproject.toml`, `dependabot.yml` | the `gpu` extra pins `transformers==4.56.2`: 4.57 made `video_processor` required and dots.ocr's remote processor omits it | dots.ocr ships a compatible processor |
| `configplusplus` `>=0.4` | `src/paddle_server`, `ignore` in `dependabot.yml` | 0.4 needs `pyyaml>=6.0.3`, `paddlex` 3.7.2 pins `pyyaml==6.0.2`: unresolvable | `paddlex` relaxes its pin |
| `torch` `>=2.14`, `torchvision` `>=0.29` | `constraint-dependencies` of `src/docforge` and `src/bge_server`; `ignore` in `dependabot.yml` | cu126 is the last CUDA index with sm_70 kernels for the production V100 and stops at torch 2.13; Dependabot does not read uv constraints, so the bump is unresolvable | the production GPU moves off Volta (lift the cap and the ignore together) |
| Python 3.15 base images | every `Dockerfile`, `ignore` of the `python` image in `dependabot.yml` | each image builds its venv in a `uv:python3.12` stage and copies it into the runtime image: bumping only the runtime `FROM` breaks the venv at runtime while CI (build only) stays green | a Python upgrade moves the build and runtime stages of all images together, with torch/paddle wheels available |
| `sqlalchemy` on 2.0.x, `asyncpg` on 0.31.x | `src/docforge/pyproject.toml` caps (`<2.1`, `<0.32`) | the deployed release runs them; 2.1 renders explicit bind casts (`%(x)s::VARCHAR`, `::INTEGER`, `::TIMESTAMP WITH TIME ZONE`), so the SQL sent to Postgres differs from production's, and the statement goldens of `src/docforge/tests/units/characterization/services/support` pin the 2.0 rendering | a release proven end to end is deployed: move both in their own pull request, goldens rewritten and `db-tests` green |
| `src/docforge` API, LLM and PDF clients on the deployed release's lines: `fastapi` 0.141.x, `pydantic` 2.13.x, `langchain-core` 1.6.x, `langchain-openai` 1.6.x (`openai` 3.8.x in the lock), `qdrant-client` 1.19.x, `configplusplus` 0.3.x, `alembic` 1.19.x, `pypdf` 6.x (6.21.4: the last 6.x, which fixes 6.17's advisories), `pypdfium2` 5.13.x; in `src/mcp`, `uvicorn` 0.52.x and `configplusplus` 0.3.x | `src/docforge/pyproject.toml`, `src/mcp/pyproject.toml` caps, and their `uv.lock` | returned to v0.31.3's versions so the app, the worker and the MCP server match the deployed release until its end-to-end proof; kept on purpose: the docling family, `pillow` 13, `filelock` 4, `mcp` 2.x and the security transitives (their older versions carry advisories); a security fix (patch) is allowed, a minor of a 0.x line or a major is not | a release proven end to end is deployed: the maintainer decides |
| model servers on the deployed release's versions: `fastapi` 0.141.x, `uvicorn` 0.52.x, `sentence-transformers` 5.6.x (`bge_server`), `pypdfium2` 5.12.x, `shapely` 2.1.x, `huggingface-hub` 1.26.x, `tokenizers` 0.23.x (`paddle_server`) | `src/bge_server`, `src/paddle_server`, `src/model_server_core` (`uv.lock` and the floors of `pyproject.toml`) | returned to v0.31.3's versions so the servers match the deployed release until its end-to-end proof; a security fix (patch) is allowed, a minor of a 0.x line or a major is not | the maintainer decides |
| `postgres` 16.x, `redis` 7.4.x, `seaweedfs` 4.38 | `compose/compose.base.yml`, `/compose` entry of `dependabot.yml` | the production deployment runs these versions on shared services; the dev images mirror them, so a major would test against something production does not run | production moves |

A hold that no longer matches the code (a lifted cap, a merged upstream fix) is corrected here and in
`dependabot.yml` in the same pull request.
