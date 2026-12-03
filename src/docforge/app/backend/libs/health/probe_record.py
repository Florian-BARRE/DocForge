# ====== Code Summary ======
# HealthProbeRecord — the one owner of the probe result stored on a collection row
# (``collection.health_probe``): it fingerprints the blobs a probe ran on, builds the record to store
# (an outcome category, a date, the fingerprint — never a provider message or an address), and reads a
# stored record back for the fleet list, returning it only while it still applies to the collection's
# CURRENT blobs. A malformed stored value reads as "no probe" (the list then says unchecked), never an
# error: a bad row must not break the list.

# ====== Standard Library Imports ======
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus
from pydantic import ValidationError

# ====== Local Project Imports ======
from ..blob_hash import BlobHasher
from .models import ProbeOutcome, StoredHealthProbe


class HealthProbeRecord:
    """Static builder and reader of the last-probe record stored on a collection row."""

    logger = loggerplusplus.bind(identifier="HealthProbeRecord")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("HealthProbeRecord is a static-only class and cannot be instantiated.")

    @staticmethod
    def fingerprint(collection: Any) -> str:
        """
        The fingerprint of a collection row's stored pipeline + search blobs.

        Args:
            collection (Any): The collection row (its ``pipeline`` and ``search`` blobs are read).

        Returns:
            str: A stable digest; it changes whenever either blob changes.
        """
        return BlobHasher.digest(
            {"pipeline": collection.pipeline or {}, "search": collection.search or {}}
        )

    @classmethod
    def build(cls, collection: Any, outcome: ProbeOutcome, checked_at: datetime) -> dict:
        """
        The JSON record to store after probing a collection row's blobs.

        Args:
            collection (Any): The probed collection row (its blobs are fingerprinted).
            outcome (ProbeOutcome): The probe's reachability outcome.
            checked_at (datetime): When the probe ran.

        Returns:
            dict: The ``collection.health_probe`` value.
        """
        record = StoredHealthProbe(
            outcome=outcome, checked_at=checked_at, blob_hash=cls.fingerprint(collection)
        )
        return record.model_dump(mode="json")

    @classmethod
    def current(cls, collection: Any) -> StoredHealthProbe | None:
        """
        The stored probe of a collection row, only while it applies to the row's current blobs.

        Args:
            collection (Any): The collection row (its ``health_probe`` and blobs are read).

        Returns:
            StoredHealthProbe | None: The record, or None when there is none, it is malformed, or the
            blobs changed since it was taken.
        """
        # 1. Never probed → nothing to show.
        raw = getattr(collection, "health_probe", None)
        if not raw:
            return None
        # 2. A malformed record reads as "never probed". Logged at DEBUG, without its content: the
        #    list reads every row on every load, so a warning here would flood the logs from one bad
        #    row (the next probe overwrites it anyway).
        try:
            record = StoredHealthProbe.model_validate(raw)
        except ValidationError:
            cls.logger.debug(
                f"Ignoring a malformed health probe record (collection={collection.id})"
            )
            return None
        # 3. A probe of older blobs no longer says anything about the current ones.
        if record.blob_hash != cls.fingerprint(collection):
            return None
        return record


__all__ = ["HealthProbeRecord"]
