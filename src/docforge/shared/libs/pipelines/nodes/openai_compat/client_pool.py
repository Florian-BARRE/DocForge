# ====== Code Summary ======
# LangChainClientPool — a process-wide pool of LangChain ChatOpenAI / OpenAIEmbeddings clients shared
# by every hosted LLM/VLM/embed node. Each such client brings its OWN openai.AsyncOpenAI (an httpx
# connection pool + TLS). The callers run inside a per-item ForEach (metagen/contextualize/enrich), so
# a fresh client per call meant N figures/chunks = N clients, none closed → connection/FD accumulation
# on the hosted endpoint. The pool caches one client per resolved CONSTRUCTION identity (endpoint,
# credentials, model, generation params, retries) so successive ForEach items and retries reuse the
# one kept-alive client. Per-invocation concerns — the UsageAccumulator callback — are NOT baked into
# construction (that would fragment the key and tie usage to a shared client); the caller passes the
# sink per call via ``ainvoke(..., config={"callbacks": [sink]})``. A node stays pure: a pooled client
# is a provider-connection resource, never DB/S3 I/O. One event loop per process (worker / app search)
# makes a loop-bound cached client safe; a client whose underlying transport is found closed is
# recreated defensively. A close-all runs at process exit (atexit) and via the explicit shutdown() the
# worker/app lifespan calls, so no connection leaks on an orderly stop (mirrors HttpClientPool).

# ====== Standard Library Imports ======
import asyncio
import atexit
from collections.abc import Awaitable, Callable
from typing import TypeVar

# ====== Third-Party Library Imports ======
import httpx2
import openai
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from loggerplusplus import loggerplusplus

_Result = TypeVar("_Result")

# Connect-phase transport errors: the connection was never established, so NO request byte reached
# the server. The openai SDK (3.x, on httpx2) wraps a transport failure as
# ``APIConnectionError(...) from <httpx2 error>``, and LangChain's ChatOpenAI wraps that again as
# ``OpenAIConnectionError(...) from <the SDK error>``: the transport error sits somewhere down the
# ``__cause__`` chain, never at a fixed depth. Only when it is one of these is a replay
# idempotency-safe (see arun()).
_CONNECT_ERRORS: tuple[type[Exception], ...] = (httpx2.ConnectError, httpx2.ConnectTimeout)
# How deep the ``__cause__`` chain is walked: the real chain is three links; the bound only guards
# against a pathological (or cyclic) chain.
_MAX_CAUSE_DEPTH = 8

# The chat cache key: every bit that shapes a distinct ChatOpenAI client. Two callers differing on any
# of these must never share a client (different credentials, model, sampling or retry behaviour).
_ChatKey = tuple[str, str, str, float, int | None, float, int | None, int, bool]
# The embeddings cache key: the embeddings client carries no sampling/seed knobs.
_EmbedKey = tuple[str, str, str, float, int]


class LangChainClientPool:
    """Process-wide registry of reusable LangChain clients, keyed by construction identity."""

    logger = loggerplusplus.bind(identifier="LangChainClientPool")
    _chat_clients: dict[_ChatKey, ChatOpenAI] = {}
    _embed_clients: dict[_EmbedKey, OpenAIEmbeddings] = {}
    _atexit_registered: bool = False

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("LangChainClientPool is a static-only class and cannot be instantiated.")

    @staticmethod
    def __underlying(client: ChatOpenAI | OpenAIEmbeddings) -> object | None:
        """Return the wrapped ``openai.AsyncOpenAI`` (the transport owner) of either client type.

        ChatOpenAI exposes it as ``root_async_client``; OpenAIEmbeddings builds it lazily under
        ``async_client._client``. Returns None for anything else (e.g. a test stand-in) so the
        closed-check and shutdown both degrade gracefully.
        """
        root = getattr(client, "root_async_client", None)
        if root is not None:
            return root
        resource = getattr(client, "async_client", None)
        return getattr(resource, "_client", None)

    @classmethod
    def __is_closed(cls, client: ChatOpenAI | OpenAIEmbeddings) -> bool:
        """Whether the client's underlying transport is closed (→ must be recreated before reuse).

        A client cached on a now-closed event loop reports its transport closed; treat any client
        whose closed-state cannot be read (no underlying transport) as open so a stand-in is reused.
        """
        underlying = cls.__underlying(client)
        is_closed = getattr(underlying, "is_closed", None)
        try:
            return bool(is_closed()) if callable(is_closed) else False
        except Exception:  # noqa: BLE001 — a probe of closed-state must never raise on the hot path
            return False

    @classmethod
    def __ensure_atexit(cls) -> None:
        """Register the process-exit close-all exactly once (lazy, on first client creation)."""
        if not cls._atexit_registered:
            atexit.register(cls.__atexit_close)
            cls._atexit_registered = True

    @classmethod
    def __atexit_close(cls) -> None:
        """Best-effort synchronous close-all at interpreter exit (no running loop expected here)."""
        if not cls._chat_clients and not cls._embed_clients:
            return
        try:
            asyncio.run(cls.shutdown())
        except Exception as error:  # noqa: BLE001 — exit-time cleanup must never raise
            cls.logger.debug(f"atexit client close skipped: {error!r}")

    @classmethod
    def chat(
        cls,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float,
        max_tokens: int | None,
        timeout: float,
        seed: int | None,
        max_retries: int,
        response_headers: bool = False,
    ) -> ChatOpenAI:
        """
        Return a pooled ChatOpenAI for this construction identity, creating it on first use.

        The per-call UsageAccumulator is NOT an argument here: pass it to ``ainvoke`` as a callback so
        the shared client is reused while usage stays attributed per call.

        Args:
            base_url (str): The chat endpoint the client is bound to.
            api_key (str): The resolved credential (the empty-key placeholder already applied upstream).
            model (str): The chat model id.
            temperature (float): Sampling temperature.
            max_tokens (int | None): Generation cap (None = endpoint default).
            timeout (float): Per-request timeout in seconds.
            seed (int | None): Sampling seed when pinned (None = unpinned).
            max_retries (int): The SDK retry count (already resolved: 0 when the caller owns its loop).
            response_headers (bool): Keep each response's HTTP headers in its ``response_metadata``
                (a quota-aware call reads the rate-limit headers there).

        Returns:
            ChatOpenAI: The cached client (a fresh one is created when absent or found closed).
        """
        cls.__ensure_atexit()
        key: _ChatKey = (
            base_url,
            api_key,
            model,
            temperature,
            max_tokens,
            timeout,
            seed,
            max_retries,
            response_headers,
        )
        client = cls._chat_clients.get(key)
        if client is None or cls.__is_closed(client):
            client = ChatOpenAI(
                base_url=base_url,
                api_key=api_key,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                seed=seed,
                max_retries=max_retries,
                include_response_headers=response_headers,
            )
            cls._chat_clients[key] = client
        return client

    @classmethod
    def embeddings(
        cls,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float,
        max_retries: int,
    ) -> OpenAIEmbeddings:
        """
        Return a pooled OpenAIEmbeddings for this construction identity, creating it on first use.

        Args:
            base_url (str): The embeddings endpoint the client is bound to.
            api_key (str): The resolved credential (the empty-key placeholder already applied upstream).
            model (str): The embedding model id.
            timeout (float): Per-request timeout in seconds.
            max_retries (int): The SDK retry count (already resolved: 0 when the caller owns its loop).

        Returns:
            OpenAIEmbeddings: The cached client (a fresh one is created when absent or found closed).
        """
        cls.__ensure_atexit()
        key: _EmbedKey = (base_url, api_key, model, timeout, max_retries)
        client = cls._embed_clients.get(key)
        if client is None or cls.__is_closed(client):
            client = OpenAIEmbeddings(
                base_url=base_url,
                api_key=api_key,
                model=model,
                timeout=timeout,
                max_retries=max_retries,
                check_embedding_ctx_length=False,
            )
            cls._embed_clients[key] = client
        return client

    @classmethod
    async def __evict_instance(cls, resource: object) -> None:
        """Drop the pooled client backing ``resource`` and close its (dead) transport.

        ``resource`` is what a factory returned — either a bare pooled client or a ``with_config``
        RunnableBinding overlaying a usage sink; the pooled client is the binding's ``.bound``. Only a
        client that IS currently pooled is evicted, so a stand-in / already-replaced client is a no-op.
        """
        target = getattr(resource, "bound", resource)
        for registry in (cls._chat_clients, cls._embed_clients):
            for key, pooled in list(registry.items()):
                if pooled is not target:
                    continue
                del registry[key]
                underlying = cls.__underlying(pooled)
                close = getattr(underlying, "close", None)
                if callable(close):
                    try:
                        await close()
                    except Exception as error:  # noqa: BLE001 — socket already dead; close best-effort
                        cls.logger.debug(f"evicted client close skipped: {error!r}")
                return

    @classmethod
    async def arun(
        cls,
        factory: Callable[[], object],
        operation: Callable[[object], Awaitable[_Result]],
        *,
        label: str = "openai-compat",
    ) -> _Result:
        """
        Run ``operation(factory())`` self-healing a dead pooled connection (mirrors HttpClientPool).

        ``factory`` builds/fetches the pooled client (a ForEach item / retry reuses the memoized one);
        ``operation`` invokes it (``ainvoke``, ``async_client.create``…). On a CONNECT-PHASE failure
        only — an ``openai.APIConnectionError`` whose ``__cause__`` chain holds a connect-phase httpx2
        error (``ConnectError``/``ConnectTimeout``), i.e. a restarted endpoint leaving the pooled
        client's ``AsyncOpenAI`` holding a dead keep-alive socket — the stale client is evicted and a
        FRESH one built by re-invoking ``factory`` (new httpx pool, DNS re-resolved) and the operation
        is retried ONCE. A connect-phase failure means the connection was never established, so NO
        request byte reached the server → replaying is idempotency-safe even for a non-idempotent call.
        A read/write timeout (``APITimeoutError``) or any other error may follow a partially-sent
        request and is re-raised unchanged, NEVER replayed here — the caller's own loop decides.

        Args:
            factory (Callable[[], object]): Builds/fetches the pooled client (chat runnable or
                embeddings client); re-invoked to get a fresh client for the retry.
            operation (Callable[[object], Awaitable]): The async call to run against that client.
            label (str): A short caller identity named in the self-heal log line.

        Returns:
            The operation's result — from the first attempt, or from the retry on a fresh client.

        Raises:
            Exception: The connect error if the retry also fails, or any non-connect error unchanged.
        """
        # 1. Run on the pooled (possibly kept-alive) client.
        resource = factory()
        try:
            return await operation(resource)
        except openai.APIConnectionError as error:
            # 2. A read/connect timeout, or a wrapped read/write/protocol error, may have sent bytes —
            #    NOT replay-safe. Only a genuine connect-phase failure (no byte sent) self-heals.
            transport_error = cls.__connect_phase_cause(error)
            if isinstance(error, openai.APITimeoutError) or transport_error is None:
                raise
            cls.logger.warning(
                f"{label} pooled connection is dead ({transport_error!r}); evicting and retrying "
                f"once on a fresh client"
            )
            await cls.__evict_instance(resource)
            fresh = factory()
            return await operation(fresh)

    @staticmethod
    def __connect_phase_cause(error: BaseException) -> BaseException | None:
        """
        Return the connect-phase transport error down ``error``'s ``__cause__`` chain, or None.

        The chain is walked link by link (bounded by ``_MAX_CAUSE_DEPTH``) because each layer — the
        openai SDK, then LangChain — re-raises the failure ``from`` the layer below it.
        """
        cause = error.__cause__
        for _ in range(_MAX_CAUSE_DEPTH):
            if cause is None or isinstance(cause, _CONNECT_ERRORS):
                return cause
            cause = cause.__cause__
        return None

    @classmethod
    async def shutdown(cls) -> None:
        """Close every pooled client's transport and clear the registry (from the lifespan / atexit)."""
        for client in list(cls._chat_clients.values()) + list(cls._embed_clients.values()):
            underlying = cls.__underlying(client)
            close = getattr(underlying, "close", None)
            if not callable(close):
                continue
            try:
                await close()
            except Exception as error:  # noqa: BLE001 — one stuck client must not block the rest
                cls.logger.debug(f"pooled client close skipped: {error!r}")
        cls._chat_clients.clear()
        cls._embed_clients.clear()

    @classmethod
    def reset(cls) -> None:
        """Drop all cached clients WITHOUT awaiting — test isolation only (no transport to close)."""
        cls._chat_clients.clear()
        cls._embed_clients.clear()


__all__ = ["LangChainClientPool"]
