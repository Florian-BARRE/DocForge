# ====== Code Summary ======
# RepetitionGuard — spots a streamed model answer that loops. A model can fall into repeating the same
# span (a dense table's row, a phrase of its reasoning) until it hits max_tokens: on a slow provider
# that is thousands of paid tokens and minutes for an answer that then fails as truncated. Fed the
# streamed text piece by piece, the guard checks whether the END of the stream is periodic — the last
# ``min_chars`` characters equal the ``min_chars`` before them shifted by one period of at most
# ``max_period`` characters — and raises GenerationRepetitionError at once, so the caller stops the
# stream early with a named cause. Bounded work: it keeps only a tail and checks every ``check_every``
# new characters; a period's check is one slice comparison.

# ====== Standard Library Imports ======
from dataclasses import dataclass, field


class GenerationRepetitionError(Exception):
    """A streamed model answer kept repeating the same span; the stream was stopped early."""


class GenerationTruncatedError(Exception):
    """A streamed model answer reached its output-token limit (finish_reason=length) unfinished."""


@dataclass
class RepetitionGuard:
    """
    Raises GenerationRepetitionError as soon as the streamed text ends in a long periodic run.

    Attributes:
        min_chars (int): How long the repeated run must be (characters) before it trips.
        max_period (int): The longest repeated unit considered (characters).
        check_every (int): How many new characters between two checks.
        label (str): What the text is (``answer`` / ``reasoning``), named in the error.
    """

    min_chars: int = 4000
    max_period: int = 400
    check_every: int = 200
    label: str = "answer"
    _tail: str = field(default="", init=False, repr=False)
    _pending: int = field(default=0, init=False, repr=False)
    _seen: int = field(default=0, init=False, repr=False)

    def feed(self, text: str) -> None:
        """
        Add a streamed piece and check the end of the stream when enough arrived.

        Args:
            text (str): The next piece of the stream (may be empty).

        Raises:
            GenerationRepetitionError: The stream now ends in a run of ``min_chars`` or more
                characters repeating a unit of at most ``max_period`` characters.
        """
        if not text:
            return
        self._seen += len(text)
        self._pending += len(text)
        # Keep only what a check can read: the run, one period before it, and a margin.
        self._tail = (self._tail + text)[-(self.min_chars + 2 * self.max_period) :]
        if self._pending < self.check_every:
            return
        self._pending = 0
        period = self.__period()
        if period is not None:
            raise GenerationRepetitionError(
                f"the model's {self.label} repeated a {period}-character span over the last "
                f"{self.min_chars}+ characters (after {self._seen} characters): stopped early"
            )

    def __period(self) -> int | None:
        """The shortest period the last ``min_chars`` characters repeat, or None."""
        tail, n = self._tail, self.min_chars
        for period in range(1, self.max_period + 1):
            if len(tail) < n + period:
                return None
            if tail[-n:] == tail[-n - period : -period]:
                return period
        return None


__all__ = ["RepetitionGuard", "GenerationRepetitionError", "GenerationTruncatedError"]
