# ====== Code Summary ======
# ReplayFailureWarning — the one owner of the warning a failed REPLAY leaves on its document. A
# replay that fails keeps the document's previous chunks served, so the document is not FAILED: it
# carries ``warning_reason`` instead, a field every read_text reader sees (explorer list and detail,
# the corpus query). The warning is therefore a fixed sentence naming only the replayed stage; the
# cause stays on the replay job (its error_type and its error, served by the job rule). Rows written
# before that rule embed the raw exception ("Replay from 'x' failed (<ExcType>: <message>) — …"):
# ``served`` rewrites them into the fixed sentence at read time, so old rows follow the rule too.

# ====== Standard Library Imports ======
import re

# The prefix of a replay-failure warning written before the rule: the stage, then the raw cause.
_LEGACY_RAW = re.compile(r"^Replay from '(?P<stage>[^']*)' failed \(")


class ReplayFailureWarning:
    """Static builder (and read-time normalizer) of a failed replay's document warning."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ReplayFailureWarning is a static-only class and cannot be instantiated.")

    @staticmethod
    def build(replay_from: str) -> str:
        """
        Build the input-free warning of a failed replay.

        Args:
            replay_from (str): The stage the replay restarted from (a node id of the stored blob).

        Returns:
            str: The fixed warning sentence naming the stage.
        """
        return (
            f"Replay from '{replay_from}' failed — the previous chunks and vectors are still "
            f"served; the replay job holds the cause. Re-run the replay or a full reingest."
        )

    @classmethod
    def served(cls, warning: str | None) -> str | None:
        """
        Serve a stored warning: an old raw replay-failure warning is rewritten, any other kept.

        Args:
            warning (str | None): The stored ``document.warning_reason``.

        Returns:
            str | None: The fixed sentence for an old raw replay failure, else the stored warning.
        """
        # 1. Only the legacy raw form is rewritten; the 0-chunk warning and the new form pass as-is.
        if warning is None:
            return None
        legacy = _LEGACY_RAW.match(warning)
        return cls.build(legacy.group("stage")) if legacy else warning


__all__ = ["ReplayFailureWarning"]
