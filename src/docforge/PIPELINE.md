# DocForge — The ingestion pipeline (living document)

> **This file is THE pipeline reference.** It is kept up to date with every change.
> Status legend: ✅ built & validated · 🔶 decision pending · ⬜ to build · 🅿️ parked code (placement to discuss)

---

## 1. Overview — the stages

```mermaid
flowchart LR
    RUN(["RUN INPUT<br/>SourceDocument + CollectionContract"])

    subgraph S1["Stage 1 — INTAKE ✅"]
        direction LR
        s1["format_probe → admission → convert → pdf_probe → content_address"]
    end

    subgraph S2["Stage 2 — PARSE ✅"]
        s2["docling (default) → granite_docling / pp_structure / paddleocr_vl / mineru / dots_ocr (escalation)"]
    end

    subgraph S3["Stage 3 — ENRICH ✅"]
        s3["figure_extract → ⟳ForEach[classify → switch×5<br/>→ ocr(escalation)/vlm per class] → enrich_apply"]
    end

    subgraph S4["Stage 4 — CHUNK ✅"]
        s4["chunker family (CHOICE):<br/>structure_aware / fixed_size / semantic"]
    end

    subgraph S5["Stage 5 — CONTEXTUALIZE ✅"]
        s5["STACKABLE methods:<br/>doc_meta · breadcrumb · sliding · llm"]
    end

    subgraph S6["Stage 6 — METAGEN ✅"]
        s6["contract-driven: document + chunk<br/>LLM+prompt per field · structured output"]
    end

    subgraph S7["Stage 7 — EMBED ✅"]
        s7["embed family: dense_sparse — dense slot (bge_server / openai_compatible)<br/>+ sparse slot (bge_server / bm25_local), each can be switched off; same bge = 1 /embed_all call"]
    end

    RUN --> S1 -->|"IntakeResult"| S2 -->|"DocumentIR"| S3 -->|"enriched IR"| S4 -->|"chunks"| S5 --> S6 --> S7
```

**Principles**: a **pure** pipeline (nodes = Config + Consumes → Produces, zero DB/S3) · the **worker** persists at the edges through the `Database` façade · the collection contract arrives as **run input** · a node is interchangeable within its **family** (a UI choice).

**Code layout**: `pipelines/nodes/` = **only the generic capabilities** (llm · ocr · vlm · **embed** · structgen · openai_compat (the shared factory) — reusable by any pipeline) · `pipelines/ingest/` = **THE ingestion pipeline**: `nodes/` **grouped by MAJOR STAGE** + **`pipeline.py` → `IngestPipeline`**, the link class that declares its families and carries the **describe** (`IngestPipeline.palette()`) that populates the UI.

```
pipelines/ingest/nodes/
├── intake/         admission · format_probe · pdf_probe · content_address · converter/gotenberg
├── parse/          parser/docling · parser/granite_docling · parser/pp_structure · parser/paddleocr_vl · parser/mineru · figure_render
├── enrich/         figure_extract · figure_classify · figure_entry · vlm_entry · enrich_apply
├── chunk/          base · structure_aware · fixed_size · semantic (flat — the stage IS the family)
├── contextualize/  base(helpers·enums) · breadcrumb · doc_meta · sliding · llm(=prep) · llm_apply* · keep_raw*
├── metagen/        base · prep(chunk_prep·document_prep) · apply(chunk_apply·document_apply) · skip (kind `metagen_skip`)*
└── deliver/        bundle (the terminal: assembles the run output that the worker persists)
```
*(`*` = internal wiring nodes, `SELECTABLE=False` — hidden from the palette's method picker.)*

The **families** (UI palette) follow the stages — each name is UNIQUE and unambiguous: `intake` ·
`converter` · `parser` · `docmeta` (language) · `render` (figure_render) · `enrich` · `chunker` · `contextualize` · `metagen` ·
`deliver` (bundle — the terminal that assembles the run output) — plus the generic
capabilities `embed` · `ocr` · `vlm` · `llm` · `structgen`. Kind convention: never repeat the family in the kind (`(ocr, mistral)` like
`(llm, mistral)`; `(contextualize, llm)` — no `_ocr`/`_context` suffixes).

> **`docmeta` family — the document's system metadata, as VISIBLE NODES of the graph.** Language
> detection is no longer buried in the parser's mapper: `(docmeta, language)` is a dedicated node,
> **placed after PARSE, before `render`/`enrich`** (chain `parse → language → render → enrich`), that
> **stamps `DocumentIR.language`** — which `figure_extract` copies onto every `FigureItem.language`,
> hence Tesseract's `lang=auto`. Config: `mode` (`auto` = offline stop-word detector on the IR's text ·
> `fixed` = forces `default_language`) + `default_language` (forced ISO 639-1, or the fallback when
> `auto` finds nothing). Togglable (the node may be absent → `language` stays `""`). Moving it out of
> the parser **bumped `ENGINE_BLOB_VERSION` (v3)**.

> **Every standard-interface call is an externalised CHAIN (complete).** An action node that
> calls a `parser`/`ocr`/`vlm`/`embed`/`llm`/`structgen` no longer hides the call: it delegates to a **chain =
> providers as nodes + fallback transitions in the graph** (`ScoreBelow(threshold)` when the family is `scored`,
> `OnFailure` otherwise), converging through `FromFirst` (best first). Uniform pattern `prep → chain → finalize`.
> **A single provider = a 1-step chain** (byte-identical to before). Shared foundation: `ChainFragmentBuilder`,
> `ChainRules.resolve()` and the `ChainWalker` (reverse reading), reused everywhere.

---

## 2. Stage 1 — INTAKE ✅ (validating + preparing the document, 5 nodes)

**Role**: check what is supplied (the contract) and produce the `IntakeResult` that the parse consumes.

```mermaid
flowchart TB
    classDef artefact fill:#eef4fb,stroke:#4a7ab5,stroke-width:1px
    classDef node fill:#e8f3ec,stroke:#2f7a58,stroke-width:2px
    classDef choice fill:#fdf3e3,stroke:#a9631f,stroke-width:2px,stroke-dasharray: 4 3

    SRC["🟦 run.source : SourceDocument<br/><i>filename · content(bytes) · declared_meta</i>"]:::artefact
    CTR["🟦 run.contract : CollectionContract<br/><i>formats · max size · metadata schema</i>"]:::artefact

    PROBE["<b>format_probe</b> (intake)<br/>─────────────<br/>detects the REAL format from the content<br/>signatures, zip, OLE2, html, text<br/>⚙️ (no config)"]:::node
    ADMIT["<b>admission</b> (intake)<br/>─────────────<br/>fail-fast gate: DETECTED format ∈ contract,<br/>empty, size, metadata (required/type/enum)<br/>⚙️ unknown_field_policy: reject|ignore"]:::node

    subgraph CONV["🔀 CHOICE — converter family (1 of)"]
        GOT["<b>gotenberg</b><br/>─────────────<br/>office/legacy/images → LibreOffice<br/>html → Chromium · pdf → passthrough<br/>⚙️ base_url · timeout_seconds=120 · username/password (remote basic-auth, opt.)"]:::choice
        FUT1["(future: direct libreoffice, …)"]:::choice
    end

    PDFP["<b>pdf_probe</b> (intake)<br/>─────────────<br/>system facts of the PDF: page count<br/>encrypted/corrupt → clear error<br/>admission cap on pages<br/>⚙️ max_pages=2000 (0 = no cap)"]:::node
    CAD["<b>content_address</b> (intake)<br/>─────────────<br/>sha256 of the ORIGINAL bytes<br/>assembles the stage output<br/>⚙️ (no config)"]:::node

    OUT["🟦 IntakeResult<br/><i>source_hash · source_format · source_content · pdf_content · preview_pdf · page_count</i>"]:::artefact

    SRC -.->|"source"| PROBE
    SRC -.->|"source"| ADMIT
    CTR -.->|"contract"| ADMIT
    PROBE -->|"OnSuccess"| ADMIT
    PROBE -.->|"probe : SourceProbe"| ADMIT
    ADMIT -->|"OnSuccess"| GOT
    ADMIT -.->|"source (cleaned)"| GOT
    PROBE -.->|"probe : SourceProbe"| GOT
    GOT -->|"OnSuccess"| PDFP
    GOT -.->|"pdf : PdfView"| PDFP
    PDFP -->|"OnSuccess"| CAD
    ADMIT -.->|"source"| CAD
    PROBE -.->|"source_probe : SourceProbe"| CAD
    GOT -.->|"pdf : PdfView"| CAD
    PDFP -.->|"probe : PdfProbe"| CAD
    CAD -.->|"ingest"| OUT
```

> **Reading**: solid arrows = control (transitions) · dotted arrows = data (bindings). A node can consume the output of **any** upstream node (e.g. `content_address` reads `admit`, `convert` AND `pdf_probe`).

### Node details

| Node | Config | Consumes (slot: artefact ← bound to) | Produces |
|---|---|---|---|
| **format_probe** | — | `source : SourceDocument` ← run | `probe : SourceProbe` |
| **admission** | `unknown_field_policy` = reject\|ignore | `source` ← run · `probe : SourceProbe` ← format_probe · `contract : CollectionContract` ← run | `source : SourceDocument` (cleaned metadata) |
| **convert / gotenberg** | `base_url` (required) · `timeout_seconds`=120 · `username`/`password` (optional — basic-auth of a REMOTE Gotenberg; empty = in-stack service, no auth; `password` masked on read/export). **Dedicated editable stage-rail card** (`StageKey.CONVERT`, kind `TOGGLE` `removable=False` = always on but configurable) — the address + auth are set in the rail through `SchemaForm`, like the `language` node. | `source` ← admission · `probe` ← format_probe | `pdf : PdfView` (None if not convertible → degradation) |
| **pdf_probe** | `max_pages`=2000 (0 = no cap) | `pdf : PdfView` ← convert | `probe : PdfProbe` (page_count) — a PDF beyond `max_pages` is rejected HERE, before parse/OCR |
| **content_address** | — | `source` ← admission · `source_probe : SourceProbe` ← format_probe · `pdf` ← convert · `probe` ← pdf_probe | `ingest : IntakeResult` |

**Failure cases (the run stops, with a precise message)**: detected format not accepted (spoofed extension included) · empty file · size exceeded · required field missing · unknown field (if reject) · invalid type/enum · generated/system field supplied · encrypted or corrupt PDF · PDF beyond `max_pages` (admission cap before parse/OCR).

**Detected formats**: pdf · docx/xlsx/pptx · doc/xls/ppt (OLE2) · odt/ods/odp · rtf · html · csv · md · txt · png/jpeg.

---

## 3. Stage 2 — PARSE ✅ (parser + IR completion)

**Role**: `IntakeResult` → **an ULTRA COMPLETE `DocumentIR`** — the structure (parser) **then** embedding the
figure images into the IR (`figure_render`). The enrich receives an IR in which every figure already carries its bytes.
(markdown/html = views generated on demand by the backend, outside the pipeline.)

> **NUL-free IR (invariant, single chokepoint)**: every parser converges in the base parser node,
> which passes the IR through `IrTextSanitizer.clean` — it removes `U+0000` (title, block text, table
> cells, figure slots). A NUL from a corrupt PDF text layer is never real content and PostgreSQL
> REJECTS it in a `text`/`jsonb`; cleaning the canonical IR once keeps chunks/embeddings/search
> text/generated metadata clean downstream. A complementary safety net at the worker's write edge
> (the `persistence/` translators → `TextSanitizer.strip_nul` on every text/jsonb value) covers any NUL introduced
> outside the parse (LLM output of metagen, enrich).

```mermaid
flowchart TB
    classDef artefact fill:#eef4fb,stroke:#4a7ab5,stroke-width:1px
    classDef node fill:#e8f3ec,stroke:#2f7a58,stroke-width:2px
    classDef choice fill:#fdf3e3,stroke:#a9631f,stroke-width:2px,stroke-dasharray: 4 3

    IN["🟦 IntakeResult (← stage 1)"]:::artefact

    subgraph PARS["🔀 CHOICE / ESCALATION — parser family"]
        DOC["<b>docling</b> ✅ (default)<br/>─────────────<br/>off-thread convert · process-wide model cache<br/>mapper → IR (blocks, tables, figures, bbox,<br/>heading tree) · quality score<br/>⚙️ do_ocr=true · do_table_structure=true"]:::choice
        GRA["<b>granite_docling</b> ✅<br/>─────────────<br/>Docling VLM pipeline IN-WORKER (DocTags, 258M)<br/>reuses the same DoclingIRMapper + score<br/>⚙️ pinned revision · force_backend_text=false · max_new_tokens=4096"]:::choice
        PPS["<b>pp_structure</b> ✅<br/>─────────────<br/>PP-StructureV3 over the NETWORK → paddle_server sidecar<br/>(POST /layout-parsing) · HTML mapper → IR<br/>⚙️ base_url · use_table_recognition=true · timeout_seconds=300"]:::choice
        VL["<b>paddleocr_vl</b> ✅<br/>─────────────<br/>PaddleOCR-VL 1.6 (VLM) over the NETWORK → paddle_server sidecar<br/>(POST /vl-parse, LAZY build) · SAME HTML → IR mapper as pp_structure<br/>⚙️ base_url · use_chart/seal/ocr_for_image_block=false · timeout_seconds=600"]:::choice
        MIN["<b>mineru</b> ✅<br/>─────────────<br/>MinerU2.5-Pro (VLM, 1.2B) GPU-ONLY over the NETWORK → mineru_server sidecar<br/>(POST /parse) · content_list → IR (bbox already [0,1])<br/>⚙️ base_url · timeout_seconds=900 · MinerU-OSL (Apache)"]:::choice
        DOC -. "ScoreBelow(threshold) → escalation" .-> GRA
        GRA -. "ScoreBelow → escalation" .-> PPS
        PPS -. "ScoreBelow → escalation" .-> VL
        DOTS["<b>dots_ocr</b> ✅<br/>─────────────<br/>dots.ocr (VLM 3B) GPU-ONLY over the NETWORK → dots_ocr_server sidecar<br/>(POST /parse, vLLM) · per-element JSON → IR (bbox px ÷ page dims)<br/>⚙️ base_url · timeout_seconds=900 · MIT"]:::choice
        VL -. "ScoreBelow → escalation" .-> MIN
        MIN -. "ScoreBelow → escalation" .-> DOTS
    end

    FR["<b>figure_render</b> (render) ✅<br/>─────────────<br/>rasterises the pages (pypdfium2, off-thread)<br/>EMBEDS the PNG crop of every figure<br/>into the IR (Block.figure.crop)<br/>⚙️ scale=2.0 · render_pages=true"]:::node

    OUT2["🟦 COMPLETE DocumentIR<br/><i>blocks + heading tree + figures with crop (bytes)</i><br/>🟦 PageRenders (full-page renders, UI)"]:::artefact

    IN -.->|"source : IntakeResult"| DOC
    DOC -->|"OnSuccess"| FR
    DOC -.->|"ir"| FR
    IN -.->|"ingest (pdf_content)"| FR
    FR -.->|"completed ir + pages"| OUT2
```

| Node | Config | Consumes | Produces |
|---|---|---|---|
| **parser / docling** | `do_ocr`=true · `do_table_structure`=true | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (share of blocks with content: text **or** table; figures = no → scan signal) |
| **parser / granite_docling** | `revision` (pinned) · `force_backend_text`=false · `max_new_tokens`=4096 | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (in-worker DocTags VLM — SAME mapper/score as docling, GPU in practice) |
| **parser / pp_structure** | `base_url` (required) · `api_key` · `use_table_recognition`=true · `use_formula/seal/orientation/unwarping`=false · `timeout_seconds`=300 (+ inherits `TimeoutRetryConfig`: `max_retries`, `retry_backoff_seconds`, `preflight_timeout_seconds`; `cold_start_wait_seconds`=300) | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (POST /layout-parsing to the `paddle_server` sidecar — NETWORK parser) |
| **parser / paddleocr_vl** | `base_url` (required) · `api_key` · `use_chart_recognition/seal_recognition/ocr_for_image_block`=false · `timeout_seconds`=600 (slow VLM; + inherits `TimeoutRetryConfig`: `max_retries`, `retry_backoff_seconds`, `preflight_timeout_seconds`; `cold_start_wait_seconds`=300) | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (POST /vl-parse to the `paddle_server` sidecar — NETWORK VLM parser, LAZY sidecar build; SAME contract + HTML→IR mapper as pp_structure) |
| **parser / mineru** | `base_url` (required) · `api_key` · `timeout_seconds`=900 (slow VLM; + inherits `TimeoutRetryConfig`: `max_retries`, `retry_backoff_seconds`, `preflight_timeout_seconds`; `cold_start_wait_seconds`=300) | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (POST /parse to the dedicated `mineru_server` sidecar — MinerU2.5-Pro VLM, **GPU-ONLY**, NETWORK; content_list→IR, bbox already normalised to [0,1]; opt-in compose profile `mineru`) |
| **parser / dots_ocr** | `base_url` (required) · `api_key` · `timeout_seconds`=900 (slow VLM; + inherits `TimeoutRetryConfig`: `max_retries`, `retry_backoff_seconds`, `preflight_timeout_seconds`; `cold_start_wait_seconds`=300) | `source : IntakeResult` ← stage 1 | `ir : DocumentIR` + `score` (POST /parse to the dedicated `dots_ocr_server` sidecar — dots.ocr VLM 3B, **GPU-ONLY**, served through vLLM; per-element JSON→IR, bbox in pixels ÷ rendered page dims → [0,1]; opt-in compose profile `dots_ocr`; MIT) |
| **parse / figure_render** | `scale`=2.0 · `render_pages`=true | `ingest : IntakeResult` ← stage 1 · `ir : DocumentIR` ← parser | `ir : DocumentIR` **completed** (crops embedded) · `pages : PageRenders` (every PDFium call goes through `PdfiumRenderer` under a process-wide lock: PDFium is not thread-safe, two concurrent renders crash the worker, #242) |

**Family contract** (`BaseParserNode`): every parser consumes `{source: IntakeResult}` and produces `{ir, score}`; no PDF → empty IR + score 0 (degradation); escalation is wired in the graph through `ScoreBelow(threshold)` — nothing to change in the engine.

**Isolation of the in-worker convert (`docling` · `granite_docling`)**: their native convert (heavy, not killable in a thread) runs in a **KILLABLE subprocess** managed by the worker (`DoclingSubprocessPool`, fork — models loaded once, reused warm, respawned after a failure), bounded by three per-collection caps on the blob: `parse_timeout_seconds` (the child is SIGKILLed beyond it), `parse_rss_limit_mb` (**RESIDENT memory watchdog, on by default**: every 0.5 s the parent samples the RSS of the child's tree — the child + the processes it spawns — and SIGKILLs it beyond the limit, through the SAME kill path as the time cap, BEFORE the cgroup OOM killer; `0` = worker default `WORKER_PARSE_RSS_LIMIT_MB` through `ParseRssLimit`, `-1` = auto = `max(budget − WORKER_PARSE_RSS_MARGIN_MB, min(2048 MiB, budget / 2))` (a fixed margin, 2048 MiB by default, left to the worker) with budget = cgroup v2 `memory.max`, otherwise host RAM, logged at worker startup; the limit is **shared** by the live parse children (the watchdog sums them); **also applied to granite/GPU** — the RSS only counts resident host memory, never CUDA virtual reservations; failure = `ParseMemoryExceededError` "parse_memory_exceeded" naming the limit + the levers: raise the limit, lighten the parse — `do_ocr`/`do_table_structure` off on docling —, split the document) and `parse_memory_mb` (optional RLIMIT_AS cap; `0` = worker fallback `WORKER_PARSE_MEMORY_MB` through `ParseMemoryFallback` for docling — **OFF (0) by default**: RLIMIT_AS bounds the VIRTUAL memory, which torch/onnx over-reserve (measured: a real 6-page PDF ≈ 5.7 GiB virtual / 2.3 GiB resident; a 4096 cap breaks the layout model's mmap) — never applied to granite; **leave `0` on granite/GPU** — an RLIMIT_AS breaks CUDA virtual reservations, so the time cap + the GPU-OOM kill are relied on instead). A parse OOM / hang / crash therefore becomes a **clean, attributed job failure** (`ParseSubprocessError`, the worker survives, the slot is freed, no lock left held) instead of freezing the worker. The **sidecar** parsers (`pp_structure` · `paddleocr_vl` · `mineru` · `dots_ocr`) are already out of process over HTTP → not concerned.

**Scan doctrine (persona-hardening — OCR by default)**: `do_ocr=true` **by default** — this is docling's *internal* OCR
(local, in-stack, no external API), which only applies to bitmap regions without a text layer: a
digital-born PDF/HTML (already carrying text) stays untouched, a scan or a photo yields searchable text
out of the box (without it an image page would SILENTLY lose all its text). It can be switched off (`do_ocr=false`) on a
purely text-only corpus. This is **orthogonal to the enrich**: docling provides the STRUCTURE + the text of the bitmap
regions, while the fine-grained decision "what is this non-text region" (`SCANNED_TEXT` / logo / photo / chart) is
always made at the **IR block grain** in the **enrich** (heuristics + models, chain + escalation + trace),
which describes/reads the figures with the powerful providers. **No scan flag upstream** (removed — it duplicated
the decision at a coarser grain); the catalogue facts `document.source_kind` and `page.is_scanned` (DB) are
**derived from the enrich classification** at persistence. ⚠️ On a scan, a low parse score can be NORMAL
— do not blindly configure a parser escalation on it.

---

## 3b. Stage 3 — ENRICH ✅ (per item on the engine primitives: ForEach + WhenEquals + FromFirst)

**Role**: for **every figure** of the complete IR — classify (5 classes), route to ITS path,
OCR with escalation, describe, then fold everything back into the IR. **Everything is graph**: routing by class =
visible `WhenEquals` transitions, OCR escalation = a per-item `ScoreBelow`, convergence = `FromFirst`.

> **Single source of the taxonomy**: the 5 classes, their branches (`FIGURE_BRANCHES`), the decorative
> classes and the classifier prompt **all derive** from `FigureKind` through `public_models/ir/figure_routing.py`.
> Adding a class = one entry in `FIGURE_ROUTING`; a class without a branch **fails at import AND at
> build** (guard), never silently at runtime again. The OCR reading travels under `FigureItem.read_text`
> (renamed from `context`, which was confusing next to `Chunk.context`).

> **Enrich knobs** (on `FigureClassifyConfig`, rendered by the dedicated `EnrichClassifyPanel` panel):
> `figure_enrich_mode` — `classified` (default, the graph below) · `uniform` (formerly `ocr_only`, alias
> accepted): the assembler emits a body WITHOUT a classifier or `WhenEquals` — every figure goes through ONE single
> treatment (`OnFailure` fail-soft). `uniform_treatment` — `ocr`: a local OCR chain → `figure_entry`;
> `vlm`: a vision chain (describe, **configurable prompt**) → `vlm_entry` (slot `figure_describe_vlm`).
> `classify_backend` — `vlm` (default) · `local`: offline classification (geometric heuristics +
> text density through `RapidOcrEngine`, model loaded once per process), **no hosted call**, same taxonomy/
> routing. Combinable; the default is byte-identical to the existing behaviour.

```mermaid
flowchart TB
    classDef artefact fill:#eef4fb,stroke:#4a7ab5,stroke-width:1px
    classDef node fill:#e8f3ec,stroke:#2f7a58,stroke-width:2px
    classDef choice fill:#fdf3e3,stroke:#a9631f,stroke-width:2px,stroke-dasharray: 4 3

    IR3["🟦 complete DocumentIR (← parse)"]:::artefact
    EXT["<b>figure_extract</b> (enrich)<br/>IR → list[FigureItem]<br/><i>crop + page_coverage per figure</i>"]:::node

    subgraph FE["⟳ ForEach (over=figures · item=figure · bounded concurrency)"]
        CLF["<b>figure_classify</b> (enrich)<br/>heuristics (full page → scanned_text,<br/>tiny → decorative) then VLM model<br/>⚙️ use_heuristics · full_page_ratio=0.85 · min_side_px=48<br/>· base_url · model · temperature"]:::node
        OC["<b>local ocr</b> (ocr/rapidocr)"]:::choice
        OR["<b>robust ocr</b> (ocr/mistral)"]:::choice
        VP["<b>vlm photo</b><br/>⚙️ caption prompt"]:::choice
        VC["<b>vlm chart</b><br/>⚙️ reading prompt + extract_table"]:::choice
        VD["<b>vlm diagram</b><br/>⚙️ searchable-rewrite prompt"]:::choice
        OCE["<b>figure_entry</b> (enrich)<br/>model-free OCR terminal<br/>read_text carried (no VLM complement)"]:::node
        VE["<b>vlm_entry</b> (enrich)<br/>terminal of the VLM branches"]:::node
        SK["<b>figure_entry</b> (enrich)<br/>explicit skip — zero spend"]:::node

        CLF -->|"kind == scanned_text"| OC
        CLF -->|"kind == photo"| VP
        CLF -->|"kind == chart"| VC
        CLF -->|"kind == diagram"| VD
        CLF -->|"kind == decorative"| SK
        OC -->|"ScoreBelow(0.5)"| OR
        OC -->|"OnSuccess"| OCE
        OR -->|"OnSuccess"| OCE
        VP -->|"OnSuccess"| VE
        VC -->|"OnSuccess"| VE
        VD -->|"OnSuccess"| VE
    end

    APP["<b>enrich_apply</b> (enrich)<br/>folds the entries into the IR<br/>(kind · ocr_text · description · data_table)"]:::node
    OUT3["🟦 ENRICHED IR<br/><i>+ per-item trace = engine records</i>"]:::artefact

    IR3 -.-> EXT -.->|"figures : list[FigureItem]"| FE
    FE -.->|"items : list[EnrichmentEntry]"| APP -.-> OUT3
```

> **Reading**: the `scanned_text` branch is **OCR-only** — local OCR escalates to robust OCR (`ScoreBelow`),
> then closes on a model-free `figure_entry` whose slot reads **FromFirst**([robust_ocr, local_ocr]): the
> terminal receives the reading of whichever ACTUALLY ran (there is **no** VLM complement after the OCR). The
> visual branches (photo/chart/diagram) are VLM chains closing on `vlm_entry`. Every terminal of the
> body produces the same `EnrichmentEntry` (collection contract).

### The nodes (`enrich` family, dedicated — in `pipelines/ingest/nodes/`)

| Node | Config | Consumes | Produces |
|---|---|---|---|
| **figure_extract** | — | `ir : DocumentIR` | `figures : list[FigureItem]` (crop + coverage; no crop = skipped) |
| **figure_classify** | `use_heuristics` · `full_page_ratio` · `min_side_px` · `base_url` · `api_key` · `model` · `temperature` · `max_tokens` · `timeout_seconds` | `figure` | `figure` (kind stamped) · `kind` (routed by WhenEquals) · `score` (unusable answer → photo at 0.3, recoverable through ScoreBelow) |
| **figure_entry** | — | `figure` | `entry : EnrichmentEntry` (model-free terminal: decorative skip / OCR-only) |
| **enrich_apply** | — | `ir` · `entries : list[EnrichmentEntry]` | ENRICHED `ir` (figure slots filled; blocks without an entry untouched) |

### The providers (generic `ocr` / `vlm` families — per item, hooks unchanged)

| Family | Node | Config | Contract |
|---|---|---|---|
| `ocr` | **rapidocr** ✅ | — (local, bundled models) | `{figure}` → `{figure(read_text filled), score=real confidence}` (**tested: 0.97 on a real image**) — escalation = a `ScoreBelow` transition |
| `ocr` | **mistral** ✅ | `base_url` · `api_key` · `model` · `timeout_seconds` | same — robust tail (/ocr API, data-url) |
| `ocr` | **paddle** ✅ | `base_url` · `api_key` · `timeout_seconds` · `cold_start_wait_seconds`=300 (one wait per node run, shared by every crop) | same — OCR of a crop through the in-stack `paddle_server` sidecar (PaddleOCR det+rec) |
| `ocr` | **tesseract** ✅ | `lang` · `oem` · `psm` | same — local/offline OCR (Tesseract binary, `pytesseract`), broad multi-language support; `lang=auto` (default) uses the document language already detected (ISO 639-1 → Tesseract pack, fallback `eng`), an explicit code (`eng+fra`) is honoured verbatim; `oem`=engine (0 legacy·1 LSTM·2 both·3 default), `psm`=page segmentation; `score`=mean per-word confidence normalised to [0,1] |
| `vlm` | **openai_compatible** ✅ | `base_url` · `api_key` · `model` · **`system_prompt`** · `max_tokens` · `temperature` · **`extract_table`** · `timeout_seconds` | `{figure}` → `{entry}` — **closes the branch** (description + parsed table + ocr_text/kind carried) |

**Proven e2e through a blob** (6 figures, the 5 classes): heuristics (3 model calls saved out of 6),
per-item escalation (the hard scan: cheap 0.2 → robust, `FromFirst` feeds the VLM with "ROBUST READ"),
chart→parsed table, decorative = zero spend, block without a crop untouched, full per-item trace in the records.

**Fail-soft (decided ✅, proven e2e)**: enrichment is *best-effort* — a provider that crashes must NOT
fail the document. The default topology wires **`OnFailure → figure_entry`** edges on classify
and on every terminal VLM: the faulty figure degrades to an entry without a description (classify failure → slot untouched;
VLM failure → kind kept, no description), the document survives, and **the failures stay traced** (`failed`
records + visible fallback). No hidden policy, no engine change: ordinary graph mechanics.
*(The classifier's fallback binds on the raw item `FromGroupInput` — the stamped figure does not exist if the
classify itself failed.)*

---

## 3c. Stage 4 — CHUNK ✅ (`chunker` family: you CHOOSE your method, like an LLM provider)

**Role**: the **enriched** IR → the RAW `Chunk`s (contextualize will enrich the text at the next stage:
breadcrumb, LLM prefix…). **A single contract for every method**: `{ir: DocumentIR} → {chunks: list[Chunk]}`
— interchangeable in the UI.

### The common foundation (`chunker/base/`) — the projection + the COMPOSITION RULES
Whatever the method, the IR is first projected into ordered **passages**, with the rules applied ONCE:
- **Figure + meaning = ONE ATOMIC unit**, rendered so that image-derived content is never mistaken for
  native prose in the chunk text: the **caption + the native text** first (real prose, verbatim),
  then the **VLM description** on its own line, the **OCR text** under `[OCR]`, and the `chart_to_data` grid under
  `[Data]` (markdown table, 1st row = header). ⚠️ **No `[Image: <kind>]` marker is emitted** (a
  deliberate choice: it carries no searchable text and would make a bare "photo"/"chart" query match a chunk
  with no answer). The **adjacent CAPTION block** is folded into the unit (parsers emit it separately —
  block_ids included); empty parts are ignored; unbreakable (`figures_atomic`) — a figure without enriched content
  (decorative, or crop only with enrich off) contributes NOTHING (rendered as `None`, never a placeholder);
- **Table → markdown**, atomic (`tables_atomic`), adjacent caption folded too — never cut in two;
- **structural furniture classified by `role`, kept but disabled** (never dropped — inspectable/re-enableable, not
  embedded): `header_footer` (IR block type), `toc` (title = exact match against the allow-list), and **`boilerplate` =
  cross-page repetition** (a pre-pass maps the normalised text of every block to its **distinct** pages;
  beyond `boilerplate_min_pages`, default 3 → BOILERPLATE; `detect_repeated_boilerplate` on/off per collection).
  **Web chrome** (navigation bars/menus, search widgets, "no results" placeholders spilled from an
  HTML page) is also filed as BOILERPLATE — conservative, only obvious chrome is demoted, never
  real prose (`detect_web_chrome` on/off per collection, default on). These passages go into separate
  furniture chunks (`role_default_enabled` → `enabled=false`), **removed from the body text**;
- an **orphan heading** (a title without its own body) is never an isolated chunk: it is folded as a breadcrumb into the
  next section (or the previous one if it comes last);
- `heading_path` + section identity computed (the parse's heading tree; **anti-cycle
  guard** on a corrupt parent chain);
- exact **tiktoken** counting (`tokenizer_encoding`, default cl100k_base; first load **off the event loop** —
  pre-load the BPE cache in the worker image: infra follow-up);
- an oversized passage is cut **into sentences**, and a sentence without a boundary (a run-on text, a URL dump) gets
  a **hard cut at the token** — *nothing non-atomic exceeds a method's cap*; an atomic unit larger
  than the window stays **alone** in its chunk (never glued to an overlap seed). The caps are soft at
  the margin of the joins (`\n\n`) — `token_count` is the honest recount of the final text.

### The methods

| Kind | Own config | Principle |
|---|---|---|
| **structure_aware** ✅ | `target_tokens`=512 · `max_tokens`=1024 · `min_tokens`=64 · `overlap_tokens`=64 · `hard_section_boundaries`=true | Packs ALONG the tree: a section boundary = a hard cut for any section ≥ `min_tokens`, **BUT** consecutive sections **< `min_tokens`** are **merged across boundaries** up to `min(target, max)` (no more over-fragmentation; a large section never absorbs and is never absorbed). The `heading_path` of a merged chunk = the **common prefix** of the coalesced sections (`[]` if unrelated, the shared ancestor otherwise). Optional overlap (size cuts only) |
| **fixed_size** ✅ | `chunk_tokens`=512 · `overlap_tokens`=64 (< chunk, validated) | The classic: windows of N tokens, blind to structure, tail repeated as overlap |
| **semantic** ✅ | `base_url` · `api_key` · `model` · `buffer_size`=1 · `breakpoint_percentile`=90 · `min_tokens` · `max_tokens` · `timeout_seconds` (+ inherits `preflight_timeout_seconds`) | **Embedding windows**: sentences → embedded context windows (an **OpenAI-compatible** endpoint exposing `/v1/embeddings`: OpenAI, vLLM, Infinity… — **NOT** the TEI-only `bge_server`, whose routes are `/embed`) → cut where the cosine distance JUMPS (percentile) = at the change of topic; size bounds afterwards. Its `preflight()` probes for the **presence of the `/embeddings` route** (404 = incompatible TEI server → actionable fail-fast BEFORE any spend, not an opaque 404 at run time) |

*(The family is open: `late_chunking`, `page_based`… will be added as one more provider.)*

**Proven e2e**: projection (merged atomic figure, markdown table, decorative/header-footer excluded,
sections computed) · structure_aware (large sections never mixed; **consecutive small sections
< `min_tokens` coalesced** across boundaries, `heading_path` = common prefix; giant paragraph cut
into sentences, consistent ids/ordinals/pages/block_ids) · fixed_size (windows + repeated overlap, overlap ≥ window rejected at build) ·
semantic (fake embeddings with 2 topics → **the cut falls exactly at the change of topic**) · blob build+validate+run.

---

## 3d. Stage 5 — CONTEXTUALIZE ✅ (`contextualize` family: STACKABLE methods)

**Role**: enrich the **search context** of the chunks without ever touching the raw text. Unlike the
chunker (an exclusive choice), these methods **stack**: a single face `{chunks} → {chunks}`, they are **chained
in the graph**, and the wiring order = the order in which prefixes accumulate in `Chunk.context`
(the embedded text will be `enriched_text` = context + raw text; the raw text stays stored, the enriched one can be re-derived).

| Kind | Adds | Cost | Config |
|---|---|---|---|
| **doc_meta** ✅ | ONE document anchor, identical for every chunk: the declared title (`title_field`), otherwise (free, deterministic fallback) the FIRST level-1 heading of the document — consumes `source` (run, declared title) AND `ir` (title fallback) | zero | `title_field`=title · `fallback_to_heading`=true |
| **breadcrumb** ✅ | the breadcrumb trail rendered from `heading_path` (`Section: A > B`) — a chunk outside any section: nothing | zero | `template` · `separator=" > "` · `max_depth` (0 = all) |
| **sliding** ✅ | the end of the previous chunk / the start of the next one (continuity at boundaries, bounded in WORDS) | zero | `prev_words=40` · `next_words=0` · templates |
| **llm** ✅ | **Anthropic's contextual retrieval**: the model reads a view of the document + the chunk and writes 1-2 situating sentences | 1 call/chunk | `system_prompt` · **`document_scope`** · `window_chunks=2` · `max_document_words=4000` · `max_concurrency=4` · **`on_error`** — the endpoint + the generation parameters (`base_url`/`api_key`/`model`/`max_tokens`/`temperature`) have moved out of the method config: they live on the **steps of the llm chain** that the ForEach body runs |

**The `document_scope` rules** (the view is built **from the chunks themselves** — no IR
consumption, the face stays uniform): `full` = the whole document (truncated to `max_document_words`, from the start) ·
`section` (default) = the sibling chunks with the same `heading_path` · **fallback**: a chunk outside any section switches to
`window` = ± `window_chunks` neighbours.

**Degradation**: a model failure on ONE chunk leaves it **raw** (`on_error=keep_raw`, logged) — the document
never fails because of a 503; `fail` for strict runs. **Recommended default order**: `doc_meta →
breadcrumb → llm` (from general to specific).

**Externalised as a chain**: the `llm` method no longer hides the model call — it compiles into
`prep → ForEach(generic llm chain [+ keep_raw]) → apply`. The `prep` (kind `llm`, the pickable method)
builds the view **once** and emits one `Prompt` per chunk **in order**; the ForEach body is a
**chain of `llm` providers** with an `OnFailure` fallback (llm is not `scored` → no `ScoreBelow`),
ended by `keep_raw` (empty Completion → `_with_context` no-op → raw chunk) when `on_error=keep_raw`;
`apply` glues the completions back onto the chunks **by order** (`zip(strict=True)`, 1 chunk → 1 call). The method
carries its `ChainSpec` in the `StackMethod` (edited through `set_stack`) — a single provider = a 1-step chain.

**Proven e2e**: every method in isolation (rendering, out-of-section fallback, word bounds, copies never mutated) ·
the LLM scopes checked by capture (the section does not see the other sections; the window fallback includes the
neighbours) · keep_raw (the faulty chunk stays raw, the doc survives) and strict fail · **stacking in a blob**:
`doc_meta → breadcrumb → llm` → the 3 prefixes in the exact wiring order.

---

## 3e. Stage 6 — METAGEN ✅ (`metagen` family: generated metadata, driven by the CONTRACT)

**Role**: fill the `origin=GENERATED` fields of the collection contract with an LLM. **The decided two-step**:
the CONTRACT declares the fields (name, type, scope) — the node CONFIG binds **per field** a prompt + an LLM.
The **field type forces the output** through structured output (JSON schema derived from `FieldType`), and the returned
value goes through a **strict coercion** (`"2024"` → int, ISO → normalised datetime, cleaned list) — a
value that cannot be coerced is **absent**, never wrong in the database.

**Externalised as a chain**: metagen does **STRUCTURED generation** (`with_structured_output(schema)`,
schema derived from the `FieldType`, strict coercion) through a generic **`structgen`** capability (`schema → GeneratedValues`,
the analogue of `vlm → EnrichmentEntry`). Each scope compiles into `prep → ForEach(structgen chain [+ skip]) → apply`:
the `prep` groups the fields by the `grouping` knob and emits one `GenerationRequest` per group; the ForEach body
is a **chain of `structgen` providers** with an `OnFailure` fallback (not `scored`), ended by `skip` (values
absent) when `on_error=skip_fields`; the `apply` glues the values back by `chunk_id` (metagen is 1 chunk → N groups,
hence a key and not the order — unlike contextualize/llm).

| Scope | Externalised nodes | Consumes → Produces |
|---|---|---|
| **document** ✅ | `document_prep → ForEach(structgen chain [+ skip]) → document_apply` | `chunks` (doc view, capped by `max_document_words`) · `contract` (run) → `meta : GeneratedDocumentMeta{values}` |
| **chunk** ✅ | `chunk_prep → ForEach(structgen chain [+ skip]) → chunk_apply` | `chunks` (ENRICHED text) · `contract` → `chunks` (`generated_meta` filled in copies) |

**A looping answer is stopped early.** A `structgen/openai_compatible` step streams its answer by default
(`stream: true`): every streamed piece of the answer, and of the reasoning a reasoning model streams first, goes
through a `RepetitionGuard`. A run of `repetition_min_chars` (4000) characters that repeats one span of up to 400
characters closes the stream at once (`GenerationRepetitionError`, category `output_repetition`) instead of paying
until `max_tokens`; a stream that still ends on `finish_reason=length` is `GenerationTruncatedError`
(`output_truncated`). Both are item failures the stage's `skip` counts. The streamed request is the same json_schema
call plus `stream=True`, and the response headers still reach the quota-aware call. Each attempt is bounded as a whole by the endpoint's `timeout_seconds` (`OpenAITimeoutError`, as
the non-streamed call); a timeout or a broken connection after the answer started is retried up to `max_retries`
(never a loop or a truncation); the stream is closed on any end, a cancel included. `stream: false` is the explicit
fallback for a provider that cannot stream a json_schema answer (no early stop then).

**The prep config** (shared, + the default endpoint inherited from `OpenAICompatConfig`, carried by every `GenerationRequest`).
The palette does not offer the prep node (internal wiring), so the stage view carries its schema (`StageView.config_schema`)
and the studio renders the metadata stage's own form from it: endpoint, API key, model and the fields below. A hosted
(`https`) stage endpoint with an empty key shows a notice on the stage:
- **`targets`**: the per-field bindings `{field · prompt (empty = auto-derived from name+type) · base_url/api_key/model
  (empty = the node's default)}` — empty = ALL the generated fields of the scope; an unknown/non-generated target →
  **loud failure before any spend**; a subset = several legitimate instances (`UNIQUE_IN_GRAPH=False`);
- **`grouping`** (the requested setting): `combined` = the fields sharing an endpoint are requested in ONE structured
  object · `per_field` = one call per field;
- `system_prompt` · `temperature` · `max_tokens` · `max_concurrency` (chunk grain) · **`on_error`** =
  `skip_fields` (default — a 503 leaves the fields absent, the document survives) | `fail`;
- **`max_failed_ratio`** (`null` default, or 0 to 1): the share of requests the `skip` terminal may absorb.

**Absorbed failures are counted, never silent.** `skip` and `keep_raw` are `FAIL_SOFT_TERMINAL` nodes: reaching one
means the chain before it failed, so the engine stamps that failure on the item's record and the ForEach record counts
the absorbed items by exception class (`item_failures`: items, failed, by error type). The worker stores the counts
per root stage on the job (`job.item_failures`), with the execution tree, for done and failed runs alike. With
`max_failed_ratio` set (on the metagen prep or the contextualize llm prep), a ForEach above it fails the run
(`ItemFailureLimitExceeded`, public category `too_many_item_failures`) with the counts in its error; `null` never
fails the run. A fallback step that succeeds is not a failure.

**The shared factory, folded**: a new generic module **`pipelines/nodes/openai_compat/`** (`OpenAICompatConfig`
mixin + `OpenAICompatHelpers.chat()/embeddings()`) — the **6 consumers** (llm/openai_compatible, vlm,
figure_classify, contextualize/llm, chunker/semantic, metagen) build their clients in the same place;
the `"unused"` literal now exists only once.

**Proven e2e**: contract-driven (USER field ignored, 1 combined call), coercions (str→int, ISO datetime,
cleaned keyword_list, non-coercible dropped), per-field LLM binding (`m-big` for the summary, default for the rest),
`combined` grouped PER endpoint vs `per_field`, unknown target → error before spend, chunk-503 → skip, enriched
text checked as input, blob `chunk → document` validated and run.

---

## 3f. Stage 7 — EMBED ✅ (generic `embed` family: the vectors, linked to the chunks)

**Role**: the LAST stage — every chunk becomes its Qdrant vectors. **The chunk stays the text element**
(raw + context + generated meta); **its vectors live apart, linked by `chunk_id`** (`ChunkEmbeddings{model,
dimension, items[]}` with `ChunkVectors{chunk_id, dense, sparse, fields}`) — the worker zips both into points.
The embedded text is the **`enriched_text`** (the whole point of contextualize). A **generic** family
(`pipelines/nodes/embed/`) — search will reuse it for queries.

| Kind | Protocol | Produces |
|---|---|---|
| **dense_sparse** ✅ | THE embedder (default kind, the only selectable one): two **independent provider slots** in ONE node — `dense` (`bge_server` · `openai_compatible`) and `sparse` (`bge_server` = BGE-M3 learned weights · `bm25_local` = local in-process BM25), each `{kind, …config of the kind}` or `null` (axis switched off; both `null` = rejected at build). An omitted slot = the in-stack `bge_server` (`http://bge_server:80`) | **dense only** (`sparse: null`) · **sparse only** (`dense: null` — no `content_dense`, lexical search only, `raw_sparse` score) · **dense + sparse** (two providers, or the SAME `bge_server` → ONE `/embed_all` call per batch). `UNIQUE_IN_GRAPH=False` (a legacy bge→openai fallback chain migrates in 2 steps) |
| **bge_server** (legacy, `SELECTABLE=False`) | former single-provider kind: delegates its calls to the `bge_server` provider (`/embed_all` with a fallback to `/embed` + `/embed_sparse` on 404) | dense **+ sparse** — kept for old blobs / test doubles; the `BlobNormalizer` migrates it to `dense_sparse` |
| **openai_compatible** (legacy, `SELECTABLE=False`) | `/v1/embeddings` through the factory (`openai_compatible` provider) | dense only — migrated to `dense_sparse{dense: openai_compatible, sparse: null}` |

**Why slots INSIDE one node, not two nodes + a join.** BGE-M3 produces dense AND sparse in ONE pass
of the model (`/embed_all`): two separate nodes followed by a merge could never issue that single call
(each node would call its own route, the server would compute twice). The `dense_sparse` node sees both slots and
decides itself: **combined** iff same `KIND`, provider `SUPPORTS_COMBINED`, and identical normalised endpoint
(`EndpointKey.normalize(url)` + path without a trailing `/` — `http://BGE:80/` = `http://bge:80`) → ONE
`_resilient(_embed_dense_sparse)` per batch under the dense slot's policy and ONE limiter lease (a combined
call = one slot). **In combined mode, only the `api_key` and the retry/timeout/concurrency policy of the
DENSE slot are used** — those of the sparse slot are then ignored (stated in the slot's `description`, visible in the UI).
Otherwise both axes go out through `asyncio.gather`, each under the retry/backoff/
`max_concurrency` policy of ITS slot (`_call_policy(axis)`). The providers live in `nodes/embed/providers/`
(`EmbedProvider`: `KIND` · `AXES` · `SUPPORTS_COMBINED` · `SPARSE_IDF` · `Config`; `EmbedProviderRegistry.kinds(axis)`
feeds the stage rail's `available` lists and `GET /capabilities` `embed_dense`/`embed_sparse`). A new
provider = one registered class, nothing to change in the node. The `preflight()` probes each DISTINCT endpoint once
(`probe_endpoints()`; `bm25_local` has no endpoint) and the reachability sweep checks EVERY slot
endpoint against the egress policy.

**`bm25_local` (explicit sparse provider).** Pure code, zero network, zero model
(`providers/bm25_local/`: `Bm25Analyzer` lowercase → NFKD accent folding → alphanumeric tokens → FR+EN
stopwords → union of the FR+EN Snowball stems; `Bm25Encoder` → saturated BM25 TF `k1=1.2`, `b=0.75` on
`blake2b`→uint32 ids). The reference length depends on the ROLE: `content_reference_length=256` (chunk body) /
`field_reference_length=8` (short metadata value); the query is the vector of its unique terms (weight 1).
Its vectors are frequencies: **the IDF is computed by Qdrant** (`Modifier.IDF`), hence `SPARSE_IDF=True`.

**IDF = derived from the CONFIG, all-or-nothing, never from the store.** `EmbedBlobResolver.layout(pipeline)` →
`VectorLayout(dense, sparse, sparse_idf)` read from the collection's embed node (default `VectorLayout()` = dense +
sparse without IDF). `QdrantVectorSchema.sparse_config(lexical, layout)` declares `content_bm25` AND every
`meta_<slug>_bm25` with `modifier=IDF` iff the sparse provider is `bm25_local`; the learned weights of `bge_server`
never carry one. ONE sparse provider per collection encodes the content, the lexical metadata values
(`EmbedRole.FIELD`) and the queries — no more hidden meta encoder nor IDF marker read from the live store.
No `content_dense` without a dense slot; a semantic field is ignored without a dense slot, a lexical one without a sparse slot.

**Store ↔ config mismatch (0.28–0.30 collections, change of sparse provider).** The live store is read as
`DeclaredVectors(dense, sparse, idf_sparse)`; `declared.mismatched(layout)` = the sparse vectors whose modifier
contradicts the config (e.g. IDF `meta_*_bm25` filled by the old local BM25 under a `bge_server` config). A
REQUIRED sparse vector that is mismatched counts as **missing**: `missing_vectors` lists it and
`needs_reindex = stored OR missing` (the `content` label is never a schema field, hence absent from
`reindex_required_fields`). It is **never written** (`MetaVectorSyncFacade` skips it, logged; indexing raises
`UndeclaredVectorError` with the `rebuild_index` hint) nor **queried**: a `search_in` target that aims at it → 422
with the rebuild hint; the DEFAULT search (without `search_in`), which does not read the store on its hot path,
consults a 30 s TTL cache of `declared` (`declared_cache.py`) and, if `content_bm25` is mismatched, searches
semantically only (or returns nothing on a sparse-only collection) with the hint "lexical axis disabled … run
rebuild_index" — never a 422.
**Old blobs**: `EmbedLegacyMigration` (on read, `BlobNormalizer`, `ENGINE_BLOB_VERSION=4`) — `bge_server` +
`embed_sparse` true/absent → `dense = sparse = {kind: bge_server, base_url, api_key, model, timeouts…}` (same
endpoint ⇒ combined); `embed_sparse=false` → `sparse: null`; `openai_compatible` → dense only; `batch_size` /
`embed_*_fields` stay at node level. `index_signature` fingerprints `dense_sparse` canonically AND accepts
the legacy equivalents: a migrated collection does NOT flip to `needs_reindex`.
**Per-slot secrets**: each slot's `api_key` is bound to the `base_url` OF THAT SLOT (`dense.api_key` /
`sparse.api_key`, the endpoint-scoped rule of `NestedSecrets`) — masked by the API, restored only if the endpoint does
not change.

**Config**: at node level `batch_size=32` · `embed_semantic_fields` · `embed_lexical_fields`; INSIDE each remote slot (`RemoteEmbedProviderConfig`) `base_url` · `api_key` · `model` (provenance, stored with the vectors) · `timeout_seconds` · `preflight_timeout_seconds` · `max_retries` · `retry_backoff_seconds` · `cold_start_wait_seconds` (bge_server only, 300 s: the bounded wait for a starting server, ingest only) · `max_concurrency` (default null → `WORKER_EMBED_MAX_INFLIGHT_PER_ENDPOINT`; cap on simultaneous embed calls per endpoint, a shared Redis semaphore injected through `ProviderLimiterRegistry`, a no-op outside the worker — leases scored by their **expiry** on the Redis **server** clock (`TIME`), FIFO admission; lease = `timeout_seconds + 15` s, returned on success but **kept until expiry** if the call times out/breaks in flight (the server is still computing the abandoned request); beyond `WORKER_EMBED_SLOT_MAX_WAIT_SECONDS` the call raises `ProviderSlotTimeout` (transient: retry+backoff, **never a split**) — only a Redis outage fails open) ·
**`embed_semantic_fields=false`** (default) — when enabled, the chunk-scope `semantic=True` fields of the contract
are embedded as **per-field named vectors** (dense `fields["keywords"]` — only the chunks that carry a
value; a list is rendered as joined text). The **read side IS wired**: a `SearchTarget{field, semantic}` on a
metadata field resolves to `meta_<slug>_dense` (through `TargetVectorResolver`, next to the read port) and the retrieve
queries it. ⚠️ **OFF by default** all the same, purely for **cost**: the default search targets are
content-only (`default_content_targets`), so without an explicit metadata query we would pay embedding + storage
for vectors that are never queried. Enable it when a collection uses per-field semantic search.
**`embed_lexical_fields=false`** (default) — the lexical mirror: when enabled, the chunk-scope `lexical=True` fields
are encoded as **per-field named sparse vectors** (`field_sparse["tags"]` → written under `meta_<slug>_bm25` by the
translator, skipped if the provider has no sparse axis). Read side wired the same way (`SearchTarget{field,
lexical}` → `meta_<slug>_bm25` through `TargetVectorResolver`). ⚠️ **OFF by default** for the same cost (sparse encoding
+ per-field storage per chunk); enable it when a collection queries a chunk-scope metadata field lexically.
Doc-scope semantic/lexical: written outside the embed node, by the best-effort `MetaVectorSyncFacade` hook after
`index()` (the Qdrant points are chunks).

**Metadata lexical = the collection's sparse provider.** The doc-scope `meta_<slug>_bm25` vectors are
encoded by the SAME sparse slot as the content (`_embed_sparse_fields`, FIELD role): `bm25_local` gives a real
BM25 ("Passation des marchés" ahead of "Exécution des marchés" on "passation des marchés"); `bge_server` gives
its learned weights (XLM-R subwords, without IDF). The lexical query (content or meta) is the single
`EncodedQuery.sparse`, sent by `TargetVectorResolver` to every targeted sparse vector; an empty sparse
(a stopword-only query under `bm25_local`) is skipped and reported (`termless_lexical_fields` → hint).
**`.dcexport` import**: the importer removes every `meta_*_bm25` from the bundle (unknown source encoder) then re-encodes
best-effort through the sparse provider of the target collection (`backfill_collection_meta_vectors(lexical_only=True)`:
dense vectors intact; a failure is tolerated, `rebuild_index` repairs).
**Meta vector not declared at indexing time**: a point carrying a `meta_*` that the Qdrant store does not declare
(chunk-scope field made semantic after creation) fails BEFORE purge/upsert with `UndeclaredVectorError`
("field 'X' has no indexed vector in this collection — run rebuild_index") instead of Qdrant's opaque 400.
**Index rebuild (`rebuild_index`, a worker job outside the pipeline)**: Qdrant does not add a named
vector to a live collection, so a field made semantic/lexical after the 1st ingestion leaves
`missing_vectors` that no reingest fills. `POST /collections/{id}/rebuild-index` admits a
**collection-level** job (`job.document_id` NULL, kind `rebuild_index`, only one active per collection — partial index
`uq_job_active_rebuild_per_collection` behind a `FOR UPDATE` on the collection row; upload/reingest refused
with 409 while it runs). The worker (`jobs/rebuild_index.py`): waits for the other live jobs (bounded) →
`StoreRebuildFacade` creates a `col_<hex>_r<ts>` from the CURRENT schema and the config's `VectorLayout` (IDF
according to the sparse provider; dense size = that of the old `content_dense`, none without a dense slot — a dense slot
added on a store that never had one raises "re-ingest the documents"), copies every point by scroll/upsert
**without dense re-embedding** while removing every `meta_*_bm25` (mixed encoders); when the old `content_bm25`
comes from ANOTHER sparse provider (IDF modifier mismatched, OR sparse half of the `indexed_embed_signature` baseline
different from the config — e.g. `bge_server` A → B, same modifier, invisible to the store) or is absent while the
config has a sparse slot, it
is removed (`QdrantStoreCopyApi` `dropped`) and **re-encoded** from the Postgres `chunk.text` (= the embedded enriched
text) by `ContentSparseReencoder` through the sparse slot, written in the SAME upsert; then it switches the stable name `col_<hex>` to an **alias** (1st time: deletion then alias
creation — a short window without an index; afterwards: an atomic `update_collection_aliases` then deletion of
the old one); a failure before the switch deletes the temp → backfills of filters + meta vectors from Postgres (the dense
meta goes through the embed provider again) → `IndexRebuildFacade.reconcile` (re-applies `enabled_override`, purges the
points of the documents deleted during the copy, recomputes `needs_reindex` **per axis** from
`collection.indexed_embed_signature`). That baseline is `<dense half>:<sparse half>` (`EmbedBaseline`, 31+1+32
chars); a baseline from before this split (a sha256 of the whole space) is still read: identical = unchanged, and its dense
half is recognised by re-hashing the config under every plausible earlier sparse slot (off, the dense
slot's `bge_server`, the in-stack `bge_server`). The flag is cleared — and `indexed_signature` + `indexed_embed_signature`
advanced to the current config — iff nothing is missing, the dense half is unchanged (or no dense slot) and the
sparse half is too OR has just been re-encoded (or no sparse slot). A changed dense half
(dense provider/model) **raises** it (`dense_space_changed` in the job summary, warning "reingest required"):
a rebuild copies the dense vectors, it never re-embeds them. Unknown baseline (never stamped) → stored flag kept.
The store schema is derived **strictly** (`EmbedBlobResolver.layout_or_raise`) by every path that CREATES it
(rebuild, import): an embed node that no longer builds fails outright (`EmbedLayoutError` naming the node, message
without input — never the `api_key`) instead of creating the default layout; `layout()` (degraded → default) stays reserved
for reads (search gates, `missing_vectors`, default-search correction).
**Import**: the bundle carries `indexed_embed_signature`; if the source was `needs_reindex` or if its sparse half
is unknown (old bundle) / different from its config, the `content_bm25` of every batch is re-encoded from the
restored `chunk.text` through the configured sparse provider (`ImportContentSparse`) — best-effort: a failure keeps the
bundle's vectors and raises `needs_reindex` (never a failed import). Dropping a collection resolves alias → physical.
**Score of a single-vector search**: a single branch ⇒ no fusion, raw score (`QdrantSearchApi.fuses`
is the only rule) and `score_kind` = `raw_dense` / `raw_sparse` (the rerank, if it scored, keeps priority).

**Per-batch robustness (retry + adaptive split)**: a transiently failing batch never loses
the document. Inherits `TimeoutRetryConfig` (`max_retries`=3, `retry_backoff_seconds`=1.5) — a transient
(429/5xx/transport blip) is retried with exponential backoff (`1 + max_retries` attempts) then, if it
still fails, the batch is **cut in two** and each half embedded independently (a smaller
batch gets through on a CPU embedder). `max_retries=0` = opt-out (a single pass, neither retry nor split).
**Timeout-splits-sooner rule**: an `httpx.TimeoutException` (client `ReadTimeout`) on a
**multi-text** batch means "batch too heavy" — retrying the SAME batch only piles load
onto an already saturated CPU embedder (amplification), so it goes **straight to the split after a single
attempt** instead of burning the retry budget; a 1-text batch (nothing to cut) or a non-timeout
transient keeps the full budget. The query pass (`encode_query_*`) is NOT wrapped (the caller
bounds its single call).
**Overload rule**: a `429` / `503` is the provider saying "busy, come back later" (the
`bge_server` returns it as soon as its bounded queue is full) — not "batch too heavy". It is retried
after the provider's `Retry-After` (if it exceeds the backoff, capped at 30 s) and is **never
split**: cutting the batch would double the requests to an already saturated server.

**Failure = fatal** (no degradation here: a chunk without a vector cannot be indexed).

**Compacted trace** (same doctrine as for bytes): in the records, a long numeric list becomes
`'<1024 numbers>'` — the real data flows intact through the graph, only the keepsake copy is compacted.

**Proven e2e**: the 3 modes of `dense_sparse` (mocked HTTP: same `bge_server` = exactly ONE `/embed_all` per
batch, two servers = separate `/embed` + `/embed_sparse`, dense only, sparse only `bm25_local` off-network + IDF),
sparse re-encoding at rebuild, sparse-only search end to end (`raw_sparse`) · batching (5 texts / batch 2 = 3 calls), enriched text checked as input, ordered chunk_id
linking, sparse present (fake bge) / cleanly skipped (dense-only), per-field vectors for semantic fields only where
the value exists (non-semantic and doc-scope ignored), blob validated+run, **records: real vectors in the live
output, `'<100 numbers>'` in the trace**.

**Delivering 0 chunks = SUCCESS-with-warning (not FAILED).** A run that reaches the `deliver/bundle` terminal
with `bundle.chunks == []` has **finished the whole graph cleanly**: the runner only returns its `RunBundle` after a run
whose `output` is not `None`, which only happens if **every node with a FAIL policy succeeded** — a REAL upstream
failure (parse exception, a failing ForEach item…) returns `output=None` and **raises BEFORE** the 0-chunk check
(→ the job stays **FAILED**, never this path). The only ways to get here with 0 chunks are therefore benign: an input
without content (image-only PDF with OCR off, blank scanned page) or a fail-soft degradation (an OCR SKIP that lost
everything). The runner stays **pure**: it does not decide — it returns the bundle as is and the **worker** persists the
document as **DONE** with `document.warning_reason` = "0 chunks — nothing recoverable" and `document.chunk_count=0`
(denormalised for the grid/overview, without an N+1 COUNT). A normal run (chunks > 0) sets `warning_reason=None` (a
re-ingest therefore clears a stale warning). The counter is stamped for **every** document at persistence.

### Dry run / preview (no persistence — INLINE in the app OR as a worker job)

Ingestion normally runs **async in the worker** (persistence at the edges). But since the engine is **pure**, the ingest
graph can also run **without** the persistence translator to produce a **preview** (`PreviewResponse`:
IR summary + the first N truncated chunks + **REAL measured cost** through `UsageSummer`, same rates as the meter + full
**trace** through `ExecutionTreeFlattener`). A failing node is **data** (`ok=false` + faulty node + partial
trace), never a 500. **Nothing is persisted** — no document, blob, vector, nor execution-tree write.
The shared PURE foundation lives in `shared_libs/pipelines/preview/` (runner · projector · contract · models · errors ·
source_resolver), reused by **both** paths:

- **INLINE (app, synchronous)**: `POST /collections/{id}/pipeline/preview`. A `PreviewRunner` runs in the API
  process (the ingest counterpart of the `SearchRunner`: `build → validate → FlowEngine.execute → assert RunBundle`, **zero**
  preflight, **zero** write). The fast path, but **limited to pipelines whose dependencies are in the app image**
  (docling, absent from the app image, does not run there). Safeguards: `PREVIEW_RUN_TIMEOUT_SECONDS` + `PREVIEW_MAX_BYTES`.
  Coordinator: `app/backend/libs/preview/service.py`.
- **WORKER JOB (async, general)**: `POST /collections/{id}/pipeline/preview/jobs` → returns a `preview_id`;
  `GET /collections/{id}/pipeline/preview/jobs/{preview_id}` polls it. The arq job `preview_pipeline`
  (`worker/backend/libs/jobs/preview.py`) runs the COMPLETE graph on the worker side (all dependencies present → covers
  **every** pipeline, docling included) and **RETURNS** the preview as an **arq job result** (kept in Redis for
  `WORKER_PREVIEW_RESULT_TTL_SECONDS` — no transient table, no migration). The uploaded bytes (already capped)
  go through the queue; an existing `document_id` is re-read from the store (never rewritten). Non-persistence guaranteed by
  a test (`tests/units/worker/test_jobs_preview.py`: no document/chunk/qdrant/s3/trace writer called). Safeguards:
  `WORKER_PREVIEW_RUN_TIMEOUT_SECONDS` + `WORKER_PREVIEW_MAX_BYTES` + `WORKER_PREVIEW_MAX_CHUNKS`. A broken blob /
  an invalid source is **data** (`ok=false`), never an exception — a poll always resolves to a `PreviewResponse`.


### Replay from a stage (`replay_from` — no re-parse)

A reingest can restart **in the middle of the graph** instead of redoing everything (e.g. a new metagen prompt no longer
re-parses the PDF). `replay_from=<stage>` on `POST /documents/{id}/reingest`, `POST /collections/{id}/reingest`
(body) and `POST /collections/{id}/documents/reingest` (query); persisted on `job.replay_from` (migration
`e5c1a8f3b7d2`, exposed in `JobStatus.replay_from`).

- **Replayable stages** (`REPLAYABLE_STAGES`, post-IR only): `enrich · chunk · metagen_chunk ·
  metagen_document · embed`. The pre-IR stages (intake/convert/parse/language/render) rewrite the IR → full
  reingest. `contextualize` is **not** replayable: it always reads the chunker's RAW text, which is never persisted (only
  the final contextualised text is) → replay from `chunk` (422 `replay_unsupported`, which says so).
- **Failure of a replay**: the JOB goes FAILED (breadcrumb + partial trace), but the DOCUMENT keeps its previous
  status (admitting a replay does not put a DONE/FAILED document back to PENDING) and receives a `warning_reason`
  — nothing is committed before the single downstream save, its old chunks/points keep being served. A replay never
  downloads the original bytes (S3): a purged source object does not make it fail.
- **Indexing (replay AND full run)**: deterministic point ids (document, ordinal) → `IngestionFacade.index`
  **upserts first** (overwrites in place), **then** purges the document's remaining points that this run did not produce
  (`delete_stale_for_document`) — a failed upsert leaves the old points served, never zero points.
- **PURE planning** (`shared_libs/pipelines/ingest/replay/` — `ReplayPlanner` · `ReplayStageMap` · `ReplaySeeder`):
  on the built graph, the planner finds the UNIQUE head node of the stage, the downstream scope (everything
  reachable from it — refused if a pre-stage node is in it), and types every downstream→upstream binding as a
  **persisted** artefact (`IntakeResult · DocumentIR · PageRenders · list[Chunk] · GeneratedDocumentMeta`); an artefact
  in flight that is not persisted is refused with its reason (`ReplayUnsupportedError`). `ReplayPlanner.allowed(group)` lists
  the stages that THIS pipeline accepts.
- **Engine**: `ResumePoint(start_node_id, seeded_outputs, downstream_ids)` (`engine/resume.py`) — the engine stays
  generic: it pre-fills the upstream root outputs and starts the walk at the head node; the downstream
  `FromNode`/`FromFirst` bindings resolve as in a full run.
- **Edges (worker)**: `ReplayRun` (`worker/backend/libs/jobs/replay.py`) re-reads the persisted state through
  `ReplaySourceFacade` (IR re-folded from blocks/tables/figures/enrichments, crops rehydrated if `enrich` replays;
  final chunks; generated document metadata), seeds the engine, runs the downstream part only (**no intake/parse in the
  trace**), translates through the same `RunTranslator` and persists through `ReplayPersistFacade` **the downstream layers only**
  (enrichments if enrich replayed, document meta if delivered, chunks always — deterministic ids (document, ordinal)
  → stable Qdrant points); blocks/pages/blobs intact; indexing through the normal path.
- **Fail-fast at the route**: `ReplayGuard` plans on the current pipeline → **422** `replay_unsupported`
  `{reason, allowed}` before any job; a document without a persisted IR → 422 (single) or `skipped_not_replayable` (bulk).
  The worker re-plans at run time (a pipeline edited in the meantime makes the job fail, named).

### Safeguards of mass reingest (backpressure + estimate)

- **Estimate confirmation**: beyond `CORPUS_REINGEST_CONFIRM_THRESHOLD` resolved documents, a bulk reingest
  without `confirm_estimate=true` is refused with **409** `estimate_required` (`ReingestEstimateGate`) carrying the
  estimate summary (`CostEstimateService` on the SAME targets); with `replay_from`, only the stage lines at/after
  the replayed stage are priced (`priced_stages`).
- **Queue backpressure**: after the fan-out cap and BEFORE creating any job, `QueueAdmission.check_bulk(n)`
  (n = targets kept − documents already RUNNING) refuses with **429** `queue_saturated` + `Retry-After`
  (`QUEUE_RETRY_AFTER_SECONDS`) if `depth + n > QUEUE_MAX_DEPTH`. A single upload/reingest is never gated.
- **Shared embedder limiter**: a Redis semaphore per endpoint (`ProviderLimiterRegistry`, see EMBED `max_concurrency`) — bounded wait → transient `ProviderSlotTimeout`, never a pass without a slot (except when Redis is unreachable).
- **Shared provider-quota ledger**: a Redis budget per account and model (`QuotaGateRegistry` → `RedisQuotaLedger`, keys `docforge:quota:*`, `WORKER_QUOTA_LEDGER_ENABLED`) fed by the provider's `x-ratelimit-*` headers; a call that the reported budget minus the calls in flight cannot cover is deferred to the reset, one above the per-minute token limit is too large. A node's allowed hours (`AllowedHours`, e.g. 22:00–04:00 `Europe/Paris`, through `ScheduleWindowGate`) defer it to the next opening (`schedule_window`). Fails open when Redis is down or refuses the keys. Consulted by the quota-aware calls below.
- **Quota-aware provider calls** (`QuotaAwareCall`, per node `quota` policy: llm, vlm and figure_classify on an OpenAI-compatible endpoint, and each structgen step): `mode: off` (default, unset) is today's call. `mode: headers` turns the SDK's retries off, admits each attempt through the ledger (and `allowed_hours`), reads the response's `x-ratelimit-*` headers, waits in place for a quota or busy refusal up to `max_inline_wait_seconds` (90 s) and `max_inline_refusals` (5), else raises `RunSuspended` (`provider_quota`, `provider_busy` or `schedule_window`). Only a refusal is resent; a timeout, transport error or 5xx is re-raised. A billing refusal, a request above the per-minute token limit (`minute_token_limit` or the headers) and a 429 with a zero limit fail at once (`ProviderBillingError`, `ProviderRequestTooLargeError`, `ProviderQuotaDeniedError`). An attempt is bounded by four request timeouts and its reservation held at least that long. The in-place budget is per call: the waits of a whole run add up across its calls and are bounded only by the job timeout (`WORKER_JOB_TIMEOUT_SECONDS`, which then fails the job as a timeout rather than suspending it). In `headers` mode a node's `max_retries` no longer applies to llm, figure_classify and structgen (SDK retries off, nothing but a refusal resent); vlm keeps its own retry loop. **Write-time check**: a node whose smallest call (its `max_tokens`, plus `IMAGE_TOKENS` for vlm and a hosted figure_classify) exceeds a declared `minute_token_limit` is refused when its config is validated, so the collection write is a 422 instead of every document failing as too large. Metagen's completion cap lives on its prep node, not on the structgen step that carries the policy: it is not checked there.
- **Docling memory cap**: RSS watchdog **on by default** `WORKER_PARSE_RSS_LIMIT_MB` (`-1` = auto, the container/host memory − `WORKER_PARSE_RSS_MARGIN_MB`, 2048 MiB by default) when the blob leaves `parse_rss_limit_mb=0`, + opt-in RLIMIT_AS fallback `WORKER_PARSE_MEMORY_MB` (default 0 = off) when it leaves `parse_memory_mb=0` (see PARSE).

---

## 4. The artefacts (the vocabulary in circulation)

| Artefact | Fields | Produced by → consumed by |
|---|---|---|
| `SourceDocument` | filename · content (bytes) · declared_meta | run input → probe, admit, convert, content_address |
| `CollectionContract` | collection_id · name · supported_formats · max_file_size_bytes · fields[] (name, type, required, filterable/lexical/semantic, origin, scope) | run input → admit (+ metagen/embed later) |
| `SourceProbe` | format · mime_type · file_size | format_probe → admission, convert |
| `PdfView` | content (bytes \| None) · preview_content (bytes \| None, display-only PDF) | convert → pdf_probe, content_address |
| `PdfProbe` | page_count | pdf_probe → content_address |
| `IntakeResult` | source_hash · source_format · source_content (original bytes — native html/md parse) · pdf_content (PDF view consumed by the parser; None if native/not convertible) · preview_pdf (DISPLAY-only PDF, never parsed — for html/md rendered natively) · page_count | content_address → **parser, figure_render** |
| `DocumentIR` | doc_id · source_hash · title · n_pages · language · blocks[] (figures with `crop: bytes` after figure_render) | parser → figure_render → **enrich, chunk** (+ backend views) |
| `PageRenders` | pages[] (png, dimensions) | figure_render → worker (blobs `page.render_blob_hash`) |
| `FigureItem` | block_id · image (bytes) · page_coverage · kind · read_text | the item of the enrich ForEach — enriched in copies along the body (classify stamps `kind`, the OCR fills `read_text`) |
| `EnrichmentEntry` | block_id · kind · ocr_text · description · data_table | the UNIFORM terminal of every enrich branch → collected by the ForEach → enrich_apply |
| `ChunkEmbeddings` | model · dimension · items[] (`ChunkVectors{chunk_id, dense, sparse, fields}`) · `dense_enabled` · `sparse_enabled` · `sparse_idf` (→ the store's `VectorLayout`) | embed → worker (Qdrant points, zipped with the chunks by chunk_id) |
| `GeneratedDocumentMeta` | values (field → coerced value) | metagen/document → worker (`document_metadata`) |
| `Chunk` | chunk_id · ordinal · text (RAW, never retouched) · block_ids (chunk↔IR relation → `chunk_block`) · token_count · heading_path · page_start/end · **context** (accumulated by contextualize) · **generated_meta** (filled by metagen) · `enriched_text` = context + text | chunker → **contextualize, metagen, embed** |

---

## 5. Reminder — the graph mechanics

- **Transitions** (control): `OnSuccess` (default) · `OnFailure` (recovery/escalation) · `ScoreBelow(threshold)` (quality escalation) · **`WhenEquals(field, equals)`** (the switch — routing by value, e.g. by figure class) · `Always`. **Priority**: `ScoreBelow > WhenEquals > OnSuccess/OnFailure > Always` (quality escalates before routing).
- **Bindings** (data): `FromRunInput(field)` · `FromNode(node_id, field)` (any upstream node) · `FromGroupInput(field)` · **`FromFirst(candidates)`** (the convergence join: after a `ScoreBelow`/`OnFailure` branching, the slot reads the FIRST candidate that actually produced — each candidate validated like a `FromNode`). Typed slots: a bare artefact class **or `list[Class]`**.
- **`ForEach`** (the per-item subgraph): `over` (an upstream `list[T]` field) · `item_field` (the item exposed to the body) · `max_concurrency` · **collection contract**: every terminal of the body produces the SAME single-slot **Artifact** (scalars such as `str` are refused) → the ForEach produces `items: list[T]` (order preserved, 1 execution record per item `body[i]`, item failure = loud failure). Escalation (`ScoreBelow`) and the switch (`WhenEquals` — with a possible **default** through an `OnSuccess` edge) work PER ITEM in the body. *(Adversarial re-audit passed: 3 crash paths fixed; progress now carries the item index — live `items_done`/`items_total` counter on the fan-out root and `failed_item_index` on failure.)*
- **Run suspension** (`RunSuspended`, control flow, not a failure): a node that cannot go on before a known instant (a provider quota exhausted until its reset, a busy provider, a schedule window still closed) raises it with a reason code (`QuotaWaitReason`, the same closed set the quota gate defers with), a timezone-aware `resume_at` and a scope of at most 8 short codes and names (enforced: a URL, a provider message or a key is refused). The engine never records it as a FAILED node and never follows an `OnFailure` edge or a `SKIP` policy for it: it leaves `FlowEngine.execute`, stamped with the ROOT stage it stopped in. A ForEach whose item suspends cancels its other items and suspends at the latest `resume_at` of the items that suspended; any other abort wins over a wait. Nodes must let it through. The ingest worker (full run or replay) keeps the job's **resume memo**, parks the job (`waiting`, through `mark_waiting`, shielded from a hard cancel) and queues the resume task deferred to `resume_at` under the quota resumer's deterministic id (`QuotaResumer.enqueue_resume`), replaying `force` and the correlation id. A dry-run preview cannot park: its inline route serves a `503` with `Retry-After` (`provider_quota_exhausted`, `provider_busy` or `schedule_window_closed`) and its worker job an `ok=false` report with the wait (`PreviewWaitReport`). The resumed run walks the graph from the start: the parse stage is served by the stage cache, and every **`MEMOIZE`** node (the paid calls: llm, vlm, structgen, figure_classify, Mistral OCR), at any depth, ForEach items included, is served what the job already paid for (`MemoHook.recall`/`remember`; one cumulative `run_memo` artefact in the artifact cache per wait, keyed by job and pipeline fingerprint, written only when a run suspends). **Progress guard**: a quota wait whose run kept no new paid output is a stalled wait (`job.wait_stalled`, reset by a wait that kept something; a busy-provider or window wait never counts); at `WORKER_QUOTA_MAX_STALLED_WAITS` (5) the job fails `provider_quota_no_progress`. **Known gap**: the calls a run paid before it suspended are not metered on the job (the per-stage meter sums a stage's records at its END event, and a suspended stage has none); they are paid once, since the resume is served them.
- **Configs**: every node = a `NodeConfig` (`extra="forbid"` → a typo in the blob **fails the build**, never ignored). Every **NETWORK** node inherits the shared `TimeoutConfig` surface (`timeout_seconds`, `preflight_timeout_seconds`) — and `TimeoutRetryConfig` (+ `max_retries`, `retry_backoff_seconds`) for those that retry — each family re-declaring only the DEFAULT it needs; **per collection in the blob**. A node that waits for a starting model server (sidecar parsers, `ocr.paddle`, the bge_server slot) adds `cold_start_wait_seconds` (300 s, 0 to 3600); the sidecar parsers and `ocr.paddle` resend a document only when it never reached the server (refused or timed-out connection, the loading gate's 503), never after a read timeout, a connection cut mid-request, a 5xx or a busy 503 (`ModelServerCall`); the worker's preflight waits for a `/health` "loading" within it and within what is left of the job's timeout, and an operator **cancel requested during that wait is honoured when it ends** (the cancel flag is checked at a root stage's start; nothing is spent meanwhile). A wall-clock budget for the whole ingest job (build, preflight and engine share one deadline) is carried by the collection field **`job_timeout_seconds`** (nullable; NULL = worker default `WORKER_JOB_TIMEOUT_SECONDS`, migration `b1c7e9a4d2f8`); several worker cadences have been moved to `RUNTIME_CONFIG` env (grace, Qdrant timeout, heartbeat, health check, reaper interval, app-side SSE poll).
- **`UNIQUE_IN_GRAPH`** (the multiplicity flag, exposed by `describe()` and rejected by the validator as a
  duplicate — `duplicate_unique_node`): **True** when a 2nd instance of the kind is a wiring error —
  stage logic and structural nodes (the 4 intake nodes · gotenberg · the parsers docling · granite_docling ·
  pp_structure · paddleocr_vl · mineru · dots_ocr — each unique per kind, but stackable in escalation because they are DIFFERENT kinds · figure_render ·
  figure_extract · enrich_apply · the 3 chunkers · breadcrumb · doc_meta · sliding · deliver/bundle · the 2
  legacy embedders bge_server · openai_compatible; `dense_sparse` is False — a legacy fallback chain migrates in 2 steps). **False** (default) when repetition is
  legitimate: providers in escalation of the SAME kind with different configs (ocr/vlm/llm), multi-branch terminals
  (figure_entry ×2 in the fail-soft), classify in escalation, multi-pass contextualize/llm.
- **Validation at creation** (before any spend): single entry · no cycle · no ambiguous fan-out · upstream bindings + compatible types · ScoreBelow ⇒ scored producer · uniqueness of single-use nodes.
- **Execution trace** (the `NodeExecutionRecord` per node): the engine emits one record per node (even on success), nested as a tree (a group nests its children, a ForEach item becomes `body[i]`). Every record **carries the `score`** of a scored node exactly as it carries the `usage` — read from the output (`getattr(output, "score", None)`), so it **survives `TraceLevel.OFF`** (no payload captured) and generalises to ANY scored leaf (docling/granite/pp_structure parser, ocr…), not only docling. **Payload capture — 3 levels (`TraceLevel`, order `off < shape < full`)**: `off` captures nothing (the SEARCH runner, which discards the record); `shape` (INGEST default) attaches a cheap and SHALLOW **shape descriptor** (`RecordTrace.summarize` → `{type, fields, sizes, item_count, hash}`, never a deep `model_dump` of the IR) inline in `input_summary`/`output_summary` — no raw content at rest; `full` (opt-in per collection through `collection.trace_verbosity`, bounded by the operator cap `WORKER_TRACE_MAX_VERBOSITY`) adds the **stripped raw payload** written to SeaweedFS by content hash (key `trace/{job_id}/{hash}`, dedups an IR unchanged between hops, job prefix for the GC) — the row only keeps `input_ref`/`output_ref` + `has_full_input`/`has_full_output`, truncated beyond `WORKER_TRACE_PAYLOAD_MAX_BYTES`. Capture is **best-effort**: a summary/store error is logged and dropped, never an ingestion failure. **After the run, the worker persists the COMPLETE TREE** on the `job_stage_event` timeline (`persist_execution_tree` façade, **materialised-path** model: root `node_path` = bare id, nested = dotted path `enrich.figures[3].vlm` · `depth` · `parent_path` · `item_index` · `score`): the root rows opened live (one per stage) are completed in place, every **nested** node (group child, ForEach item instance) is inserted. Exposed flat on `GET /jobs/{id}/events` (the UI rebuilds the tree from `node_path`/`depth`; parent-before-child pre-order, ForEach items by increasing index). A FAILED run persists the PARTIAL tree too: the engine returns the tree built up to the faulty node (leaf `status=error`), the runner CARRIES it on `PipelineRunError.record`, and the worker persists it (best-effort, before the `mark_failed` — a persist failure never masks the job's real error) → the trace of a FAILED job shows the same nested tree up to the failing node, reconciled by `(job_id, node_path)` like a success. A failure that is too early (invalid graph, preflight, rehydrate) has no record → only the live root rows remain, as before.

---

## 6. 🔶 Pending decisions / 🅿️ parked code

| # | Subject | Status |
|---|---|---|
| 1 | ~~`is_scanned` (global or per page)~~ **CLOSED**: flag removed from the ingest — the truth is decided at the **IR block** grain (enrich, heuristics + models); `pdf_probe` = system facts only (pages, readability); `source_kind`/`page.is_scanned` (DB) derived from the enrich classification at persistence | ✅ decided |
| 2 | ~~Scan → OCR routing~~ **SETTLED (revised by persona-hardening)**: `do_ocr=true` by default (docling's internal OCR, local, bitmap regions only; can be switched off on a text-only corpus) for the text of scanned regions; the **enrich** additionally classifies (`SCANNED_TEXT`/logo/photo/chart) and OCRs/describes the figures with the powerful chains (see §3) | ✅ decided |
| 3 | ~~`figure_render`~~ **PLACED** (decision): end of the **parse** stage (`parse` family) — the IR comes out "ultra complete", every figure carries its crop; the enrich prepares nothing, it decides. **`MarkdownSerializer`** stays 🅿️ parked (backend view, placement to discuss with the backend) | ✅ / 🅿️ |
| 4 | ~~**Worker**: remap the block ids onto the document UUID at persistence (otherwise a PK collision between collections/versions)~~ **DONE**: the block-id remap lives in `worker/backend/libs/persistence/run_id_remap.py` (`RunIdRemap.block_id`, id prefixed by the document) | ✅ done |

---

*Last update: the 7 stages (INTAKE → EMBED) built, wired into the default blob and validated at build.*

---

## 7. The design surface (default = lean product · advanced = headless API — zero hard-coded text)

**The default is preflight-clean** — `default_blob()` ships **ON** only the stages reachable with
the in-stack services (`intake`/`parse` docling · local `contextualize` · `embed` bge_server). The
**provider-hosted** stages — figure `ENRICH` (VLM) and chunk/document `METAGEN` (LLM) — ship **OFF**, their
recommended providers pre-filled but **never run**: a fresh collection ingests any
document with **zero external config**. Enabling them is an explicit opt-in in the studio (flip the stage +
a real endpoint). This is what makes `WORKER_PREFLIGHT_ENABLED` **on by default** safe (no
placeholder is ever in a graph run out of the box — see [`docs/architecture.md` §3](../../docs/architecture.md#collection--contract-fail-fast-at-build)).

**Discovery first** — `GET /api/v1/pipelines`: the list of the available design surfaces
(`{key, title, description, design_url, inspect_url, edit_url, stages_view_url, stages_apply_url}`) — the ONLY
call the UI knows in advance; everything else is discovered.

**Business presets (curated starting points, NOT a new engine)** — every pipeline façade carries
a small set of `presets`, each one = a **curated default blob** (validation-passing, provider-hosted stages
**OFF** except in `albert`, assembled by the same assembler/façade). They are **discoverable**: `GET …/ingest` and `GET …/search`
return `presets: [{name, label, description, is_default}]` (schema-driven, the UI and the MCP show them).
Creation selects them by name — `CreateCollectionRequest.preset` (ingestion, used only if
`pipeline` is omitted) and `CreateCollectionRequest.search_preset` (`search` blob). The existing default is not
touched (golden blob unchanged, **no `ENGINE_BLOB_VERSION` bump**).

| Pipeline | Preset | Blob | Why |
|---|---|---|---|
| ingest | `standard` *(default)* | `default_blob()` | The full stock: intake·parse·local contextualize·dense+sparse embed; provider-hosted enrich/metagen OFF. The balanced one. |
| ingest | `light` | `light_blob()` | The cheapest core: intake·parse·chunk·embed only (no enrich/contextualize/metagen). The fastest, all local. |
| ingest | `ocr_scan` | `ocr_scan_blob()` | Scanned/image documents: enrich ON in `uniform`+`ocr` mode wired on a **local RapidOCR** chain (no mistral escalation) → every scanned figure/page read as searchable text. Stays local and free. |
| ingest | `high_precision` | `high_precision_blob()` | Finer chunks (`target_tokens=256`/`max_tokens=512`/`overlap_tokens=96`) for higher retrieval precision; hybrid-ready (dense+sparse) out of the box. |
| ingest | `albert` | `albert_blob()` | The stock pipeline with figure enrich and chunk/document metagen **ON**, every hosted node on Albert API (`https://albert.api.etalab.gouv.fr/v1`) by its model **aliases**: `openweight-medium` for the figure descriptions and the metadata, `openweight-small` for the one-word figure classifier; each with `quota: {mode: headers, minute_token_limit: 128000}`. The scanned-text OCR keeps only local RapidOCR. The key is left empty (flagged in the studio, refused at preflight before any spend) since an off stage is not stored and could not keep its endpoint. Metagen calls nothing until the contract declares a generated field. Re-enabling a stage after turning it off restores the stock endpoints, not Albert's. |
| search | `hybrid` *(default)* | `default_blob()` | Dense (semantic) + sparse (lexical) fusion with RRF — the most robust recall. |
| search | `hybrid_rerank` | `rerank_blob()` | Hybrid then an in-stack cross-encoder rerank of the top candidates (precision at the head of the list; one more rerank pass). |
| search | `dense_only` | `dense_only_blob()` | Purely semantic retrieval: the `normalize` node is configured with `content_modalities="semantic"` (the default of a query without `search_targets` queries ONLY the dense vector). An explicit target list always wins. |

> The `content_modalities` knob (`hybrid`/`semantic`/`lexical`, default `hybrid`) of the `(query, normalize)` node
> **only shapes the default** of a query without explicit targets — the collection's embedder decides
> which axes really exist (a missing axis degrades cleanly).

> **Diagnostic knob `measure_branch_contribution` (`(retrieve, hybrid)` node, default `False`)** — measures
> the dense-vs-sparse share of the fused pool. When `True`, EVERY retrieval also runs **two concurrent probe
> queries** (dense-only + sparse-only) AFTER the authoritative hybrid call → **3× the Qdrant
> queries** of that collection (+1 wall-clock round trip), **best-effort** (a failed probe never
> fails the search). The breakdown comes out **only** as Prometheus series
> (`docforge_search_branch_contribution_ratio{branch}` + `docforge_search_branch_probe_total{outcome}`) —
> it changes **neither the retrieved candidates nor the API response**. A per-collection field of the search blob
> (`extra="forbid"`), never a query flag (multi-tenant cost safety + zero API ripple); **no
> `ENGINE_BLOB_VERSION` bump** (an ingest-only ratchet; the search normalizer has no version stamp — an
> earlier stored blob takes the `False` default through `SearchBlobNormalizer`).

**The collection contract is schema-driven** — `GET /api/v1/collections/contract-schema` exposes the identity and
the limits of the collection (including `job_timeout_seconds`) as **JSON Schema** — the same mechanism as a node's
`config_schema` — and the UI renders it through `SchemaForm`, so that a new contract field **shows up
automatically** in the form without dedicated front-end code.

**The canvas UI is removed** (the POC editor page `/ingest/editor`, the React feature `pipeline-editor/` and the
`recipes` with it): the product renders a fixed-shape **stage rail**; the graph level stays served as a
**headless API** (contracts kept and tested) for a future advanced mode.

### The PRODUCT surface (the stage rail — two calls to open)

| Call | Content | Where it comes from |
|---|---|---|
| `GET /api/v1/pipelines/ingest` | **lean** payload: `palette.families` (the families with title/description/`mode`, every node card: kind · labels · described `config_schema` · typed AND described I/O slots · `error_policy` · `unique_in_graph` · `scored` · `switch_fields`) + `blob` (the default topology, validated with 0 issues) + `issues`. The advanced blocks (`run_inputs`/`mechanics`/`artefacts`) stay `null` — never computed here | `register_family()` + `describe()`; `default_blob()` |
| `POST …/ingest/stages/view` | blob → the canonical ordered stages view (toggles, providers, chains, stack — disabled = greyed out, never hidden), `stages` being DIRECTLY the list (no more double envelope) **+ the folded validity verdict** (`valid`, `issues`, `build_error`): no more priming `/inspect` call on opening | `StateReader` + `StageViewer` + build/validate |
| `POST …/ingest/stages/apply` | blob + ONE stage action (`enable/disable_stage` · `set_provider` · `set_config` · `set_chain` · `set_stack`) → recompiled blob (cascades and re-wiring on the server side) + stages view + `valid`/`issues` + `notices` | `StageCompiler` (the same assembler as `default_blob()`) |
| `POST /api/v1/collections/{id}/pipeline/stages/apply` | ONE stage action applied to the collection's **STORED** pipeline → validated → **persisted** through the PATCH write path (canonicalize + `config_version`) if valid AND changed (`persisted=false` + notice otherwise, nothing written); response = **redacted** stages view + `valid`/`issues`/`notices`/`needs_reindex` — an LLM never round-trips the full blob | `CollectionStageApplier` (app) → `StageCompiler` + `BlobSecrets.restore` |

**`set_config` — `mode`** (`StageConfigMerge`, applied to EVERY branch: named intake, `convert`, parse/embed
chain head, single-config stage): `replace` (default, backward-compatible) = the dict IS the new
config; `merge` = `{**current, **patch}`, a `null` value deletes the key (back to the schema default) —
editing a single key keeps all the others, secrets included (the MCP `apply_collection_stage` passes
`merge` by default).

**Provider slots of the embed stage** (`EmbedSlots`, `stages/embed_slots.py`): the view carries
`StageView.slots` (embed only, `[]` elsewhere) = `[ProviderSlotView{slot: "dense"|"sparse", title,
description, provider: kind|null (null = axis switched off), available (SELECTABLE kinds of the axis: dense =
`bge_server`·`openai_compatible`, sparse = `bge_server`·`bm25_local`), config ({kind,…} masked | null),
config_schemas ({kind: JSONSchema})}]`, dense then sparse; an omitted slot reads as the in-stack `bge_server`;
`StageView.config` stays the full config of the head. **`set_provider{stage: "embed", slot, kind}`**: `kind:
null` switches the axis off (refused with a notice if the other one is already off); same kind = no-op (endpoint + key kept);
a kind incompatible with the axis = notice, nothing changes; a new kind = a fresh slot — a chosen `bge_server` takes
the bge `base_url` of the other slot so that the combined call holds; `slot` absent = the former behaviour (1-step
chain). **`set_config{stage: "embed", slot, config, mode}`** edits `config[slot]` of the head through
`StageConfigMerge` (endpoint-scoped secret rules) while keeping the slot's `kind`; editing a switched-off slot = notice.

**Secrets and provider identity** (`SecretIdentity`, shared by compiler ↔ write): a secret
(`api_key`/`password`) OMITTED or MASKED keeps the key of the SAME provider AT THE SAME ENDPOINT — same id, family AND
kind, with an unchanged normalised **effective** endpoint (explicit `base_url`, otherwise the `Config`'s default: omitted
≡ explicit default; scheme/host/port/path normalised, trailing slash ignored); for a chain step (positional
ids `{prefix}_{i}`), (kind, position) is checked against the stored kind, then a sibling of the same kind at the
same EXPLICIT `base_url` (reordering); a different kind NEVER restores. **A change of
endpoint NEVER carries the key** (anti-exfiltration): `BlobSecrets.restore` raises
`SecretReentryRequired` (→ 422 on the PATCH, on snippet import and on the collection route above);
`ChainSecretCarry` sets the mask + a "must be re-entered" notice (so the build-safe completion cannot
turn it into a silent `""`); a `set_config` `merge` that changes `base_url` removes the secrets
not supplied again — including the NESTED secrets of items that follow the node's endpoint (a target without
its own `base_url`). Only an explicit `""` clears — or a `null` on a secret field in `merge` (→ `""`).
**Nested secrets** (`NestedSecrets`): any key named as a secret INSIDE a config (dicts/lists,
e.g. `targets[*].api_key` of `(metagen, document_prep)`/`(metagen, chunk_prep)`) is masked on read /
export / snapshot, and restored only from the stored item with the same identity (path + `field` +
effective endpoint = its `base_url`, otherwise the node's). **Nested endpoint override**: the parent's
key is inherited ONLY if the override's `base_url` is empty or normalised identical to the parent's
(`SecretIdentity.scoped_secret`, applied AT RUN TIME by `BaseMetagenNode` for the targets and by
`BaseStructGenNode` (`(structgen, openai_compatible)`) for the endpoint of the `GenerationRequest`);
otherwise the override sends ITS key, possibly `""`. A key is bound to the `base_url` declared next to it: an
override WITHOUT a `base_url` calls the parent's endpoint with the parent's key and its own `api_key` is
ignored — moving the parent therefore never drags an override's key along. On the write side, a target with a foreign `base_url`, or a
structgen step whose `base_url` matches no keyed endpoint of the prep (`RequestSecretGuard`), that OMITS
its `api_key` is refused (`SecretReentryRequired`, 422) — an explicit `""` declares an override without a key.
The `password` of `(converter, gotenberg)` lives under `base_url`: covered by the same rule.
`set_chain`/`set_provider`/`set_stack` (llm chain) inherit the omitted secret from the current step of the same
provider at the same endpoint BEFORE the build-safe completion. Build/validation errors go through
`ValidationMessage` (pydantic `errors(include_input=False)`): never an input value (hence never a secret)
in a `build_error`, a 422 or a log.

### The ADVANCED surface (headless — no UI consumer today)

| Call | Content |
|---|---|
| `GET …/ingest?full=true` | the same payload, **complete** palette: + `run_inputs` (the run's input contract: `source`, `contract`), + `mechanics` (the edge vocabulary: conditions + priority, bindings including `from_first`, containers, policies — each with its parameter form), + `artefacts` (every artefact with its docstring + JSON Schema). Described **on demand only** — the common payload never pays for them |
| `POST …/ingest/inspect` | blob → build → validate → explore: `valid` + `issues` + `explored` (the described tree). A broken blob comes back as DATA (`valid=false` + issues, `build_error` if it cannot be built) — never as an HTTP error |
| `POST …/ingest/edit` | blob + graph operations (`add_node` · `remove_node` · `set_binding` · `set_after` · `set_condition` · `set_config` · `add_loop` · `set_loop_prop` · `insert_fragment`) applied on the server side — the editing/healing semantics live next to the invariants → edited blob + `valid`/`issues` + `explored`; an impossible operation = `edit_error` as data (original blob returned) |

**Endpoints wired and tested at real boot** (TestClient on the real entrypoint: discovery, lean surface,
`?full=true`, stages view/apply, broken/healthy inspect, edit).
**Rule**: a field (config, slot, artefact) without a `description` = non-compliant — locked by a test.
