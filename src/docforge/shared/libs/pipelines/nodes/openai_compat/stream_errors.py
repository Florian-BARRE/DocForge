# ====== Code Summary ======
# StreamErrors — gives a streamed structured call's failures the classes the non-streamed LangChain call
# raises, so one failure is counted and classified the same way whichever path ran it: a provider status
# error goes through LangChain's own openai-error mapping (``OpenAIAPIError``, ``OpenAIRateLimitError``,
# ``OpenAIAuthenticationError``…), a timeout becomes ``OpenAITimeoutError`` and a broken connection read
# mid-stream (an ``httpx2`` transport error the SDK does not wrap there) ``OpenAIConnectionError``.

# ====== Standard Library Imports ======
from typing import NoReturn

# ====== Third-Party Library Imports ======
import httpx2
import openai
from langchain_openai.chat_models import base as langchain_openai_base


class StreamErrors:
    """Static mapping of a streamed call's failure onto the non-streamed call's error classes."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("StreamErrors is a static-only class and cannot be instantiated.")

    @staticmethod
    def timeout(request: httpx2.Request, cause: BaseException) -> NoReturn:
        """Raise the non-streamed call's timeout class for an attempt that outran its bound."""
        raise langchain_openai_base.OpenAITimeoutError(request) from cause

    @staticmethod
    def reraise(error: BaseException) -> NoReturn:
        """
        Raise ``error`` as the non-streamed LangChain call would have raised it (chained to it).

        Args:
            error (BaseException): The failure of the streamed attempt.

        Raises:
            Exception: The LangChain class for a provider or transport error; ``error`` otherwise.
        """
        # 1. A transport failure read mid-stream: the SDK only wraps the ones of the request itself.
        if isinstance(error, httpx2.TimeoutException):
            raise langchain_openai_base.OpenAITimeoutError(error.request) from error
        if isinstance(error, httpx2.TransportError):
            raise langchain_openai_base.OpenAIConnectionError(
                message=f"stream interrupted: {type(error).__name__}", request=error.request
            ) from error
        # 2. Provider errors: LangChain's own mapping (it re-raises what it does not map).
        if isinstance(error, openai.APIError):
            try:
                raise error
            except openai.BadRequestError as bad_request:
                langchain_openai_base._handle_openai_bad_request(bad_request)
            except openai.APIError as api_error:
                langchain_openai_base._handle_openai_api_error(api_error)
        raise error


__all__ = ["StreamErrors"]
