# ====== Code Summary ======
# StructGenConfig — the config of a structgen step. A structured-generation call takes its primary
# endpoint from the REQUEST (resolved by the prep node from the contract targets), so a step needs no
# endpoint at all: its config is an OPTIONAL endpoint OVERRIDE, empty by default. This is the chain
# seam — the head step leaves it empty (it uses the request's per-field endpoint), and a fallback
# step sets a concrete robust endpoint that wins over the request's. Everything else that shapes the
# call (system prompt, text, temperature, max_tokens) travels on the request, not here — except an
# optional per-step ``seed``, a deployment knob for reproducibility that has no place on the request,
# and the step's quota policy (``quota``, off by default) for the endpoint it calls.

# ====== Third-Party Library Imports ======
from pydantic import Field

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import TimeoutRetryConfig
from shared_libs.pipelines.base.quota import QuotaPolicyField


class StructGenConfig(TimeoutRetryConfig, QuotaPolicyField):
    """Optional endpoint override for one structgen step (empty = use the request's endpoint).

    Timeout/retry come from ``TimeoutRetryConfig``, but ``timeout_seconds`` KEEPS its 0-means-inherit
    override semantics (0 = use the request's timeout). ``max_retries`` is forwarded to the LangChain
    client in the openai-compatible step.
    """

    base_url: str = Field(
        default="",
        description="Endpoint override; empty = use the request's endpoint (the chain-head default).",
    )
    api_key: str = Field(
        default="",
        description="API key for this step's OWN base_url. Ignored while base_url is empty (the step "
        "then calls the request's endpoint with the request's key); empty with a base_url = the "
        "request's key only when it is the request's own endpoint, else no key.",
    )
    model: str = Field(default="", description="Model override; empty = the request's model.")
    timeout_seconds: float = Field(
        default=0.0,
        ge=0.0,
        description="Per-request timeout override (s); 0 = the request's timeout.",
    )
    seed: int | None = Field(
        default=None,
        description="Optional sampling seed forwarded to the endpoint; None = unpinned (the "
        "provider's default). Set it to pin reproducible generations on a deployment.",
    )
    stream: bool = Field(
        default=True,
        description="Stream the answer (and the reasoning a reasoning model streams first) and stop "
        "it as soon as it starts repeating itself, with the cause GenerationRepetitionError, instead "
        "of paying for it until max_tokens. false = one non-streamed call: the explicit fallback "
        "for a provider that cannot stream a json_schema answer (no early stop then).",
    )
    repetition_min_chars: int = Field(
        default=4000,
        ge=100,
        le=50000,
        description="How long (characters) a run repeating the same span must be before the "
        "stream is stopped (stream=true only). The default lets legitimate lists of identical "
        "values (zeros, N/A, blank cells) through and still stops a looping answer in the first "
        "tenth of a 16k-token output. Raise it if a legitimate answer repeats a longer block.",
    )


__all__ = ["StructGenConfig"]
