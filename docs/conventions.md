# Conventions

The code conventions the linters do not enforce, the changes that must travel together, and the
traps of the local checks. The checks themselves are in `AGENTS.md` (root) and `CONTRIBUTING.md`; the
structure and its guards are in [architecture.md](architecture.md).

## 1. Code conventions (not enforced by the linters)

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
  on `src/model_server_core` ([architecture.md](architecture.md) §2); the SDK's sync modules are
  generated from their async twins by `src/docforge_sdk/scripts/generate_sync.py` (never edited by hand).
- Thin entry points, injected configuration: only an entry point or composition root reads the
  process config (`RUNTIME_CONFIG`); every other module receives its settings as parameters.
- One short facade per package or layer, collaborators behind it: the `Database` façade over the
  stores, which routers and worker jobs use instead of a store client.
- Explicit contracts and data: an abstract class or typed model per family, enums for closed sets,
  named constants. Fail fast with a named error and a precise cause; a catch-all only at a boundary,
  and it logs. One logger per unit (`loggerplusplus`), narrated as `START`/`END` with key=value, no
  debugging `print`, no secret in a log.
- One unit, one responsibility, at most 400 lines per file (Python, TypeScript and TSX).

The mechanical guards of these rules (node purity, layers, config reads, file size, canonical IR, the
frontend layering and navigation) and their allowlists are listed in [architecture.md](architecture.md)
§6.

## 2. If you change X, also change Y

| Change | Also | Enforced by |
|---|---|---|
| a backend router model (`src/docforge/app/backend/routers/**/models.py`) | the OpenAPI snapshot and the SDK models (and the MCP tool for a new endpoint), steps in `CONTRIBUTING.md` | `sdk-parity` check |
| an ingest node kind | `src/docforge/PIPELINE.md` | `test_doc_coherence.py` |
| an API route | [rest-api.md](rest-api.md) | `test_doc_coherence.py` |
| an env var of the app or worker config | [configuration.md](configuration.md) | `test_doc_coherence.py` |
| a repo path named in backticks in the top-level docs or `AGENTS.md` | the doc (the path must exist) | `test_doc_coherence.py` |
| a compose file | keep the `compose.*.yml` name; run `make config-check-all` (Docker, not in the CI gate) | `test_doc_coherence.py` |
| a model server's structure (`src/bge_server`, `src/paddle_server`, `src/mineru_server`, `src/dots_ocr_server`) or the `src/model_server_core` contract | the four servers stay SYMMETRIC (config, `<Name>Server(ModelServer)`, thin entrypoint, `ModelService`, Dockerfile, `uv.lock` path dependency), [architecture.md](architecture.md) §2 | review |
| a ratchet allowlist (`config_reads_allowlist.json`, `file_size_allowlist.json`, a `_ALLOWED` set) | only lower or drop an entry, with the code change that earns it | the ratchet's own test |
| the version | `scripts/set_version.sh X.Y.Z` (docforge, mcp and SDK in lockstep; bge and paddle version on their own) | `test_version_alignment.py` |

These tests live under `src/docforge/tests/units/` (`coherence/` for the first ones).

## 3. Traps of the local checks

- `tests/rag_eval` runs as `python -m pytest` (it imports `tests.rag_eval.*`; `tests/` has no `__init__`).
- `tests/db` (`-m db`) needs a real Postgres (`TEST_POSTGRES_*`): only the CI's `db-tests` job runs it.
- `src/bge_server`, `src/paddle_server`: sync with `--extra cpu`, then `uv run --no-sync`
  ([dependencies.md](dependencies.md)).
- `src/model_server_core`: `pytest -q` fails 9 tests of `tests/device/test_cpu_budget.py` outside Linux
  (`os.sched_getaffinity` is Linux-only); the CI runs on Linux. Its `mypy .` types against Linux on any host.
- A local stack whose seaweedfs dies with "permission denied": `services/docforge/s3_config.json` must
  be mode 644 (`compose/README.md`, "Dev scenario notes").
