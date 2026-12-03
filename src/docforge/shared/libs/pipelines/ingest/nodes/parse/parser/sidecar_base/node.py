# ====== Code Summary ======
# SidecarParserNode — the abstract base of every parser that is a NETWORK client of a model sidecar
# (dots_ocr, mineru, paddleocr_vl, pp_structure), not an in-process engine. It POSTs the PDF bytes to
# the sidecar's ENDPOINT (raw body, optional bearer, optional per-request query params), retries
# through the pooled client, and maps the sidecar's per-page block contract into the canonical IR via
# the engine's MAPPER. It inherits BaseParserNode's PDF-view resolution, empty-IR degradation, quality
# score and ScoredOutput, and implements the sidecar call + preflight (endpoint reachability) once. An
# engine subclass declares ONLY its registry KIND/NAME/docs, Config, ENDPOINT, MAPPER and
# ``_query_params`` (its sub-pipeline toggles, or None). Wire a sidecar parser as an OFF-by-default
# ScoreBelow escalation head after standard docling, never in the default/light blob: the sidecars
# are heavy, slow and optional. dots_ocr, mineru and paddleocr_vl build their model lazily on the
# first request; pp_structure is built by paddle_server at startup, in the background: its port is
# open meanwhile and /health answers 503 "loading" until the pipeline can serve. A call that meets a
# STARTING sidecar (refused, or 503 "loading") waits for it, bounded by ``cold_start_wait_seconds``.

# ====== Standard Library Imports ======
from abc import abstractmethod

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.http_pool import HttpClientPool
from shared_libs.pipelines.nodes.model_server import ModelServerStartup
from shared_libs.pipelines.nodes.openai_compat import EndpointReachability
from shared_libs.pipelines.nodes.retry import NetworkRetry
from shared_libs.public_models import DocumentIR, IntakeResult

# ====== Local Project Imports ======
from ..base import BaseParserNode
from .config import SidecarParserConfig
from .mapper import SidecarIRMapper


class SidecarParserNode(BaseParserNode):
    """Abstract sidecar parser: the shared HTTP call + preflight; children declare their differences.

    PDF-only: the sidecar renders pages itself, so with no PDF view the base degrades to an empty IR
    (score 0), the correct behaviour for an escalation step. Registers nothing (no KIND).
    """

    Config = SidecarParserConfig
    UNIQUE_IN_GRAPH = True
    NATIVE_FORMATS = frozenset()

    # The sidecar route the PDF bytes are POSTed to (e.g. "/parse"). Set by each engine.
    ENDPOINT: str
    # The engine's response → IR adapter. Set by each engine.
    MAPPER: type[SidecarIRMapper]

    @abstractmethod
    def _query_params(self) -> dict[str, bool] | None:
        """The sub-pipeline toggles forwarded as query params, or None when the sidecar takes none."""
        ...

    async def preflight(self) -> None:
        """Verify the sidecar can serve and its token is accepted, before any spend.

        Probes the sidecar's ``/health`` route and requires a 200; a 401/403 surfaces a rejected bearer
        token. The model servers open their port before their model is built: while paddle_server
        builds pp_structure (or after a failed build) /health answers 503, which fails here as "not
        ready" instead of letting the job spend its earlier stages. dots_ocr, mineru and paddleocr_vl
        build their model lazily on the first parse request, so their /health is 200 before it.
        The worker's preflight sweep may wait out a "loading" answer (``startup_wait_seconds``).
        """
        config: SidecarParserConfig = self.config
        await EndpointReachability.check_ready(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            timeout_seconds=config.preflight_timeout_seconds,
        )

    def startup_wait_seconds(self) -> float:
        """The bound of the wait for this sidecar while it starts (the worker's preflight reads it)."""
        config: SidecarParserConfig = self.config
        return config.cold_start_wait_seconds

    async def _parse(self, source: IntakeResult) -> DocumentIR:
        """POST the PDF bytes to the sidecar and map its response into the canonical IR.

        Args:
            source (IntakeResult): The intake result carrying the PDF-view bytes to parse.

        Returns:
            DocumentIR: The IR mapped from the sidecar's per-page block contract.
        """
        config: SidecarParserConfig = self.config
        # 1. Build the request — the raw PDF bytes ride in the body, the optional bearer token in the
        #    headers, and the enabled sub-pipelines (if the engine has any) as query params.
        headers = {"Content-Type": "application/pdf"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        request_kwargs: dict = {"content": source.pdf_content, "headers": headers}
        params = self._query_params()
        if params is not None:
            request_kwargs["params"] = params

        async def _post(client: httpx.AsyncClient) -> dict:
            """One async call per document — raw PDF bytes in the body (the retryable operation)."""
            response = await client.post(self.ENDPOINT, **request_kwargs)
            response.raise_for_status()
            return response.json()

        # 2. The pooled client keeps the connection alive across retries (headers ride per-request)
        #    and self-heals a dead socket left by a sidecar restart; non-transient errors re-raise.
        #    A sidecar still STARTING outlasts those seconds of retries: the call then waits for it
        #    (bounded by cold_start_wait_seconds) and is made once more.
        startup = ModelServerStartup(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            wait_seconds=config.cold_start_wait_seconds,
            probe_timeout_seconds=config.preflight_timeout_seconds,
        )
        payload = await startup.run(
            lambda: NetworkRetry.run(
                lambda: HttpClientPool.run(
                    _post, base_url=config.base_url, timeout=config.timeout_seconds
                ),
                max_retries=config.max_retries,
                retry_backoff_seconds=config.retry_backoff_seconds,
                label=f"parser '{self.KIND}'",
            )
        )

        # 3. Map the sidecar's clean per-page block contract into the canonical IR.
        return self.MAPPER.map_response(
            payload, doc_id=source.source_hash, source_hash=source.source_hash
        )


__all__ = ["SidecarParserNode"]
