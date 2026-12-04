# ====== Code Summary ======
# ChatTokenEstimate — the token estimate a quota-aware chat call is admitted with: what the provider
# will count against its token limits before the call goes out. Text counts about one token per four
# characters, each image a flat IMAGE_TOKENS, and the completion cap (max_tokens) in full, since the
# provider reserves it. Deliberately approximate: the provider counts with its own tokenizer, and its
# headers recalibrate the shared budget after every call.

# ====== Standard Library Imports ======
import math
from collections.abc import Iterable

# ====== Third-Party Library Imports ======
from langchain_core.messages import BaseMessage

# Characters per token for text (the usual rule of thumb for English and French text).
CHARS_PER_TOKEN = 4
# Tokens counted for one image part (a document crop at a vision model's usual tiling).
IMAGE_TOKENS = 1_000


class ChatTokenEstimate:
    """Static token estimate of one chat request."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ChatTokenEstimate is a static-only class and cannot be instantiated.")

    @classmethod
    def of(cls, messages: Iterable[BaseMessage], max_tokens: int | None) -> int:
        """
        Estimate the tokens one chat request counts.

        Args:
            messages (Iterable[BaseMessage]): The request's messages (text or multimodal parts).
            max_tokens (int | None): The completion cap; None counts nothing for the completion.

        Returns:
            int: The estimate (prompt text, images, completion cap).
        """
        chars, images = 0, 0
        for message in messages:
            content = message.content
            if isinstance(content, str):
                chars += len(content)
                continue
            for part in content:
                if isinstance(part, str):
                    chars += len(part)
                elif isinstance(part, dict) and part.get("type") == "image_url":
                    images += 1
                elif isinstance(part, dict):
                    chars += len(str(part.get("text", "")))
        return math.ceil(chars / CHARS_PER_TOKEN) + images * IMAGE_TOKENS + (max_tokens or 0)


__all__ = ["CHARS_PER_TOKEN", "IMAGE_TOKENS", "ChatTokenEstimate"]
