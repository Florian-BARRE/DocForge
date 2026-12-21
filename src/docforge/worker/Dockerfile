# syntax=docker/dockerfile:1.7

###############################################################################
# Build note:
# Built with src/docforge/ as context (the worker needs shared/ + worker/):
#   docker build -f worker/Dockerfile -t docforge-worker:latest .
###############################################################################

###############################################################################
# Stage 1: Python dependency builder (uv + Python 3.12)
#
# Goal:
# - Create the WORKER's dedicated virtual environment at /opt/venv
# - Install the locked base dependencies PLUS the heavy worker group
#   (docling, rapidocr-onnxruntime, pypdfium2, pillow) — the app image never carries them
# - Pre-download the tiktoken BPE cache so an offline/air-gapped worker never fetches at runtime
###############################################################################
FROM ghcr.io/astral-sh/uv:0.9.30-python3.12-bookworm-slim@sha256:e5b65587bce7de595f299855d7385fe7fca39b8a74baa261ba1b7147afa78e58 AS py-build

WORKDIR /workspace

# Tell uv where to create the project environment (copied into the runtime stage).
# UV_HTTP_TIMEOUT: the GPU extra pulls a large torch wheel (~2 GiB) plus docling model deps; uv's
# default 30s read timeout intermittently aborts that download on slow CI runners — give it room
# (applies to both the cpu and gpu `uv sync` paths).
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_HTTP_TIMEOUT=600

# Copy lock metadata first to maximise Docker layer-cache reuse: dependency layers
# only rebuild when pyproject.toml or uv.lock changes.
COPY pyproject.toml uv.lock ./

# Torch wheel variant: cpu (default, ~200 MB) or gpu (CUDA 12.8, multi-GiB).
# CPU keeps the image small enough for a CPU dev VM; docling runs fine on CPU torch.
#   GPU: docker build --build-arg TORCH_VARIANT=gpu ...  (+ NVIDIA Container Toolkit on the host)
ARG TORCH_VARIANT=cpu

# Install the locked dependencies for the WORKER image.
# --frozen: fail if the lock is out of sync; --no-dev: skip dev tooling;
# --group worker: the heavy model runtimes only this image needs;
# --extra ${TORCH_VARIANT}: steers torch to the cpu (or gpu) wheel index (see pyproject uv sources).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --group worker --extra "${TORCH_VARIANT}"

# Pre-populate the tiktoken cache (the chunker's tokenizer): the first get_encoding()
# downloads BPE data over the network — baked here so runtime needs no egress.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken_cache
RUN /opt/venv/bin/python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

###############################################################################
# Stage 2: Runtime image (minimal Python runtime)
#
# Goal:
# - Contain only what the worker needs to run:
#     /opt/venv            -> the prebuilt environment (base + worker group)
#     /opt/tiktoken_cache  -> the pre-downloaded tokenizer data
#     (-gpu only) RapidOCR's torch weights, baked into /opt/venv by worker/scripts/prefetch_gpu_ocr.py
#     /app/shared          -> the shared socle (pipelines, public_models, services)
#     /app/worker          -> the worker (entrypoint, config, backend)
# - Run the long-lived arq queue server as the container's process
###############################################################################
FROM python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS runtime

# OCI image metadata — declares the image's license + source (GPL-3.0 compliance: the
# full license text lives in the PUBLIC source repo linked here).
LABEL org.opencontainers.image.title="docforge-worker" \
      org.opencontainers.image.description="DocForge arq ingestion worker" \
      org.opencontainers.image.source="https://github.com/Florian-BARRE/DocForge" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# Runtime best practices:
# - PYTHONDONTWRITEBYTECODE: no .pyc files written to disk
# - PYTHONUNBUFFERED: logs appear immediately in stdout/stderr
# - PATH: make the uv-built venv the active Python environment
# - TIKTOKEN_CACHE_DIR: point the tokenizer at the baked cache (no runtime download)
# - MALLOC_ARENA_MAX: caps glibc malloc arenas at 2. No `cpus:` limit is set in compose, so
#   glibc otherwise scales arenas to the HOST's core count — inflating RSS for this
#   multi-threaded native stack (torch/OpenMP, OpenCV/rapidocr) well past what the process
#   actually needs (this worker already runs at ~89% of its 5g compose memory limit).
# - TORCHDYNAMO_DISABLE: docling's VlmPipeline (granite-docling parser) UNCONDITIONALLY calls
#   torch.compile() on the VLM model (hf_transformers_model.py, py<3.14). torch.compile needs a
#   compile backend this SLIM runtime deliberately lacks — no C++ compiler for the CPU Inductor
#   (fails with "InvalidCxxCompiler: No working C++ compiler"), and Triton chokes on the prod GPU
#   (Tesla V100, sm_70). It fails lazily at the FIRST generate() → docling's opaque "Pipeline
#   VlmPipeline failed". We never want torch.compile here; disabling dynamo makes it a no-op so the
#   model runs eager everywhere (correct, only marginally slower for a 258M model).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken_cache \
    MALLOC_ARENA_MAX=2 \
    TORCHDYNAMO_DISABLE=1

# System shared libraries the model stack loads at runtime. docling's PDF/image path and the
# OpenCV pulled by rapidocr-onnxruntime link against X11/GL client libs even when run headless —
# without them the parse stage dies at import (e.g. "libxcb.so.1: cannot open shared object file").
# The tesseract packages back the (ocr, tesseract) provider: pytesseract is a thin wrapper that
# shells out to the `tesseract` binary, so it must be present in the image; tesseract-ocr-osd is the
# orientation/script-detection data; and each tesseract-ocr-<lang> pack is a language model — this
# curated set (eng/fra/deu/spa/ita/por/nld) is what delivers the broad-language OCR. Add more of the
# same tesseract-ocr-<lang> packs to widen coverage.
# --no-install-recommends keeps the layer minimal; the apt lists are dropped to shrink the image.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        libxcb1 \
        libxrender1 \
        libxext6 \
        libsm6 \
        tesseract-ocr \
        tesseract-ocr-osd \
        tesseract-ocr-eng \
        tesseract-ocr-fra \
        tesseract-ocr-deu \
        tesseract-ocr-spa \
        tesseract-ocr-ita \
        tesseract-ocr-por \
        tesseract-ocr-nld \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/worker

# Non-root runtime user with a real home directory: docling/rapidocr/huggingface_hub resolve
# their model cache from $HOME/.cache/huggingface (HF_HOME) by default, so unlike the app/mcp
# images this one needs a writable, addressable home — NOT nested under /app/worker or
# /app/shared, because compose/overlays/compose.dev.yml bind-mounts host source directly over both of
# those paths, which would shadow (and in prod, simply never seed) a cache dir placed inside
# them. --create-home materializes /home/appuser owned by the new user.
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --create-home --home-dir /home/appuser \
        --shell /usr/sbin/nologin appuser

# Pin HOME explicitly (don't rely on nsswitch/passwd resolution) so huggingface_hub's default
# cache path ($HOME/.cache/huggingface) is deterministic regardless of how the container is run.
ENV HOME=/home/appuser

# WORKDIR above created /app/worker as root (it predates the COPYs below, so their --chown
# never touches it) — chown the directory itself too, or appuser can read everything inside it
# but can't create NEW entries (e.g. `logs/`) directly under it.
RUN chown appuser:appuser /app/worker

# Pre-create the exact cache directory Docker mounts the persistent volume onto (see
# docker-compose.yml's docforge_worker_hf_cache), owned by appuser. Docker seeds a freshly
# created named volume from whatever already exists (content + ownership) at its mount target
# in the image, so a fresh volume on a clean deploy comes up appuser-writable instead of
# root-owned (which would crash the first docling parse with a cache-write PermissionError).
RUN mkdir -p /home/appuser/.cache/huggingface && chown -R appuser:appuser /home/appuser

# Copy the prebuilt virtual environment and the baked tokenizer cache from the builder, owned by
# the runtime user (execute access to the venv, read access to the pre-populated tiktoken cache).
COPY --from=py-build --chown=appuser:appuser /opt/venv /opt/venv
COPY --from=py-build --chown=appuser:appuser /opt/tiktoken_cache /opt/tiktoken_cache

# Drop root for the actual process — the apt install and chown steps above still ran as root,
# which is fine since only the final runtime layer's process user matters. The COPY steps below set
# their owner with --chown, whatever the current user.
USER appuser

# GPU image only: bake the GPU OCR's weights. On a GPU the parse runs docling's OCR through RapidOCR's
# torch backend, whose weights are not in the rapidocr wheel; without this step RapidOCR downloads
# them during the first parse of every new parse subprocess, inside the document's time limit. Run as
# appuser (who owns /opt/venv, where RapidOCR stores them) in this stage, which has the GL libraries
# its OpenCV import needs. A failed download fails the build. The CPU image runs the onnxruntime OCR,
# whose weights ship in the wheel: nothing to do. Only the script is copied first, so a change to the
# rest of the code keeps this layer cached instead of downloading the weights again.
ARG TORCH_VARIANT=cpu
COPY --chown=appuser:appuser worker/scripts/prefetch_gpu_ocr.py /app/worker/scripts/prefetch_gpu_ocr.py
RUN if [ "${TORCH_VARIANT}" = "gpu" ]; then python /app/worker/scripts/prefetch_gpu_ocr.py; fi

# Copy the shared socle then the worker itself (worker/config bootstraps the
# shared_libs alias from /app/shared/libs at startup). --chown so appuser owns /app/worker and
# can create `logs/` under it at runtime if LOGGING_ENABLE_FILE is turned on.
COPY --chown=appuser:appuser shared /app/shared
COPY --chown=appuser:appuser worker /app/worker

# Start the queue server: arq loads WorkerSettings, connects Redis, runs startup
# (all store clients instantiated once), then polls the queue until SIGTERM.
CMD ["arq", "entrypoint.WorkerSettings"]
