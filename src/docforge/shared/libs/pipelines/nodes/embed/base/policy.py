# ====== Code Summary ======
# EmbedCallPolicy — the per-endpoint call policy one embed axis runs under: its retry budget, backoff,
# endpoint (the limiter key — empty for an in-process encoder), concurrency cap and, for a model server,
# the bounded wait for it while it starts. The embed node's
# resilient retry/split frame and its limiter slot read ONLY this, so a dense slot and a sparse slot
# pointing at different servers each retry and queue under their own policy, while a combined call
# runs under the one shared endpoint's policy.

# ====== Standard Library Imports ======
from dataclasses import dataclass
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.model_server import ModelServerStartup


@dataclass(frozen=True, slots=True)
class EmbedCallPolicy:
    """The retry + limiter policy of one embed call site (an axis, or the combined call)."""

    max_retries: int = 3
    retry_backoff_seconds: float = 1.5
    endpoint: str = ""
    max_concurrency: int | None = None
    timeout_seconds: float = 60.0
    # The wait for a STARTING model server (None: the endpoint is not a model server, never waited).
    startup: ModelServerStartup | None = None

    @classmethod
    def from_config(
        cls, config: Any, startup: ModelServerStartup | None = None
    ) -> "EmbedCallPolicy":
        """
        Read a policy off any config carrying the shared retry/endpoint knobs (missing → defaults).

        Args:
            config (Any): A provider slot config or a single-provider embed config.
            startup (ModelServerStartup | None): The provider's startup wait, when it is a model
                server (``EmbedProvider.startup()``).

        Returns:
            EmbedCallPolicy: The policy (an in-process provider has no endpoint → no limiter slot).
        """
        return cls(
            max_retries=getattr(config, "max_retries", 3),
            retry_backoff_seconds=getattr(config, "retry_backoff_seconds", 1.5),
            endpoint=getattr(config, "base_url", "") or "",
            max_concurrency=getattr(config, "max_concurrency", None),
            timeout_seconds=getattr(config, "timeout_seconds", 60.0),
            startup=startup,
        )


__all__ = ["EmbedCallPolicy"]
