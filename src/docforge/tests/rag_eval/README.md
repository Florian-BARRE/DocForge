# RAG retrieval benchmark (QASPER)

A lightweight, **zero-API-cost** benchmark to check whether DocForge's retrieval is well
parameterised — and specifically whether the **structure-aware chunker** surfaces the right section
of a long document.

## Two corpora, two questions
- **`qasper`** (default) — QA over **full scientific papers**: long, explicitly **sectioned**
  documents, each question shipping the gold **evidence paragraph(s)**. Sections are large, so it
  measures **retrieval quality** end-to-end (parse → structure-aware chunk → hybrid retrieve → does a
  retrieved chunk *cover* the evidence). Its sections are almost all >64 tokens, so it does **not**
  discriminate chunk granularity (default `min_tokens=64` never coalesces anything → default ≈ strict).
- **`regulatory`** — a **synthetic** stack of short single-clause articles (~20 tokens each), generated
  deterministically (no network, no API). This is the shape that makes the chunker's granularity knob
  **matter**: under the default a handful of neighbouring clauses coalesce into one chunk, under strict
  (`min_tokens=0`) every clause stays its own chunk. Same clause topics recur across several regulations
  with different values, so a query must resolve to the **right document's** clause — the cross-file
  disambiguation a real regulatory RAG faces. Use it to answer *"default vs strict chunking — which
  retrieves better on short-section docs?"*

(BEIR-style passage benchmarks are 1 chunk/doc and test neither.)

## Cost & footprint
- Runs on the **default pipeline**: docling + structure-aware chunk + doc_meta/breadcrumb context +
  **BGE-M3 dense+sparse (local)**. Enrich (VLM) and metagen (LLM) stay OFF → **no paid API, 0 €**.
- The dataset is pulled page-by-page from the HuggingFace datasets-server HTTP API (no `datasets`
  dependency) and cached under `data/` (git-ignored). A slice of ~150 papers is plenty.

## Layout
- `metrics.py` — pure retrieval metrics (coverage, hit@k, recall@k, MRR). **Unit-tested, no stack.**
- `qasper.py` — QASPER loader + HTML rendering (headings per section) + evidence extraction.
- `synthetic.py` — the deterministic short-clause **regulatory** corpus (pure, unit-tested).
- `harness.py` — thin REST client + the eval loop (`run_eval`, `compare_configs`, `client_from_env`).
- `runner.py` — CLI: run/compare chunk configs against the live stack and print hit@k + MRR.
- `test_metrics.py`, `test_synthetic.py` — unit tests (`python -m pytest tests/rag_eval/test_*.py`).
- `test_harness_blob.py` — the harness's benchmark blob through the real app's stage routes and the
  collection-creation validation (no stack): an override the node configs reject fails here.
- `test_rag_eval_live.py` — a `live`-marked smoke test (tiny end-to-end against the running stack).
- `fusion_documents.py`, `fusion_corpus.py` — the fictitious **slides + PDF** corpus and its judged
  queries (pure, unit-tested).
- `pdf_writer.py`, `pptx_writer.py` — stdlib writers that turn that corpus into real `.pdf` and `.pptx`
  files (no new dependency; unit-tested through pypdf and the slide XML).
- `branch_contribution.py` — reads the dense/sparse branch share from two `/metrics` scrapes.
- `fusion_benchmark.py`, `fusion_runner.py` — the fusion comparison and its CLI (below).
- `data/` — **git-ignored** cache of downloaded rows.

## Run it

Unit tests (no stack, no network):
```bash
cd src/docforge && uv run pytest tests/rag_eval/test_metrics.py
```

Live smoke (stack up; a few papers):
```bash
export DOCFORGE_TOKEN=$(docker compose -f compose/compose.dev-cpu.yml \
  exec -T docforge_app printenv AUTH_ROOT_TOKEN | tr -d '\r')
cd src/docforge && uv run pytest tests/rag_eval/test_rag_eval_live.py -m live -s
```

Chunk sweep — retrieval quality on real papers (default vs strict, big sections → same result):
```bash
export DOCFORGE_TOKEN=$(docker compose -f compose/compose.dev-cpu.yml \
  exec -T docforge_app printenv AUTH_ROOT_TOKEN | tr -d '\r')
cd src/docforge && uv run python -m tests.rag_eval.runner --corpus qasper --papers 8 --sweep
```

Chunk sweep — the one that actually diverges (short-clause synthetic regulations):
```bash
cd src/docforge && uv run python -m tests.rag_eval.runner --corpus regulatory --papers 6 --sweep
```

Each run **purges** prior benchmark collections (name prefix `🔬 BENCH · `) and creates fresh, clearly
named ones: `🔬 BENCH · <corpus> · <config> · <n> docs`.

Env: `DOCFORGE_API_BASE` (default `http://localhost:10040/api/v1`), `DOCFORGE_TOKEN` (required).

## Reading the numbers
- **hit@k** — fraction of questions whose gold evidence appears in the top-k retrieved chunks.
- **MRR** — mean reciprocal rank of the first covering chunk.
- The `--sweep` compares `min_tokens=64` (default, coalesces tiny sections) vs `min_tokens=0` (strict
  one section = one chunk). Higher hit@k / MRR = better retrieval for that config on this corpus.

## Fusion comparison (slides + PDFs, measure only)

Does the hybrid search rank a long PDF chunk above the slide that answers the query, and would `dbsf`
or the cross-encoder rerank change that? `fusion_runner.py` measures it; it changes no default.

- **Corpus**: three fictitious slide decks (`.pptx`, a few short bullets per slide) and three
  fictitious PDF reports (long prose reusing the same vocabulary), 24 judged queries: 16 answered by a
  slide bullet, 8 by a report sentence. A hit is relevant only when it comes from the gold **file** and
  covers the gold evidence (the unit tests check that no other document covers it).
- **One collection**, product-default ingestion (with the harness's CPU-safe embed) and the stock
  `hybrid_rerank` search preset; the corpus is ingested once, then every query runs under `rrf`,
  `dbsf`, `rrf+rerank` and `dbsf+rerank` through the per-request `fusion` and `rerank` knobs of
  `POST /collections/{id}/search`.
- **Branch share**: the benchmark turns `measure_branch_contribution` on in that collection's own
  search blob and reads `docforge_search_branch_contribution_ratio` from `/metrics` before and after
  each strategy. It is the share of the fused **candidate pool** (the prefetch depth, not the top 10)
  found by both branches, by dense only and by sparse only. It needs `METRICS_ENABLED` and one API
  process (the histogram is per process); otherwise the column says `not measured`. `--no-branches`
  skips it (it costs three Qdrant queries per search, on this throwaway collection only).

It needs a **running stack** (parse, embed, Qdrant and the reranker): nothing here simulates one.
```bash
export DOCFORGE_TOKEN=$(docker compose -f compose/compose.dev-cpu.yml   exec -T docforge_app printenv AUTH_ROOT_TOKEN | tr -d '')
cd src/docforge && uv run python -m tests.rag_eval.fusion_runner
```

It prints one Markdown table: hit@1/5/10 and MRR overall, the same split by where the answer lives
(slide or PDF), **PDF first on slide questions** (slide-answered queries whose first hit is a PDF: the
observed defect), the branch shares, and notes. A rerank strategy whose answers were not scored by the
cross-encoder is flagged `rerank degraded`; a search that keeps failing is counted and scored as a
miss; an incomplete ingestion is printed as such and exits 1. Exit 2 = no reachable stack. The
collection is left for inspection (prefix `🔬 BENCH · `, purged by the next run). 24 queries is a
small sample: one query moves hit@k by about 0.04, so read differences below that as noise. Changing
the default fusion or turning the rerank on by default is a behaviour change, decided from this table
and shipped separately.

## Regression gate (non-blocking, manual)

`gate.py` turns the metrics above into a pass/fail check against a committed baseline. It is exercised
by the **`retrieval-quality` GitHub workflow** — `workflow_dispatch`-only (no schedule, no push/PR),
never `needs:`-ed by any other workflow, so it **reports** a regression (the job goes red) but blocks
no merge. The workflow installs a pinned Compose v5 (the runner's v2 refuses the scenario's
`include:`, see `compose/README.md`), builds the current tree (`compose.dev-cpu.yml --profile full up
--build --wait`, authentication on), runs the deterministic **synthetic `regulatory`** corpus (never
QASPER — that stays a manual `runner.py` diagnostic), then compares (the same run also checks the
conversion corpus of `tests/live/conversion_corpus` and an MCP journey):

- **Gated** (fail on >0.05 absolute regression vs baseline): `hit@5`, `hit@10`, `MRR`.
- **Reported, not gated**: `hit@1` (too jittery on 48 queries).
- **Integrity failures**: fewer documents ingested than the corpus holds, or corpus drift.

The `compare()` helper is pure and serviceless — its unit tests run in the fast gate
(`pytest tests/rag_eval -m "not live"`), added to `.github/workflows/gate.yml`.

**Baseline** lives in `baselines/regulatory.json` (tracked — NOT under `data/`, which is gitignored).
It ships as an all-zero **placeholder** (`seeded: false`), so the gate reports but cannot meaningfully
regress-test until seeded. Seed it from the first successful workflow dispatch, or locally against a
live dev-cpu stack:
```bash
cd src/docforge && uv run --no-sync python -m tests.rag_eval.gate --update-baseline
```
then commit the updated `baselines/regulatory.json` deliberately.
