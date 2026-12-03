# ====== Code Summary ======
# ImportedSecrets — the provider keys of an imported collection. An export bundle never carries a key:
# every secret was replaced by the redaction marker on the way out. Stored as is, that marker would be
# sent to the provider as a key and shown on a read exactly like a real key, so nothing would tell the
# user the key is gone. This unit blanks every marker of the bundle's pipeline and search blobs (no
# key) and names each one, so the transfer result can list the keys to re-enter.

# ====== Standard Library Imports ======
from __future__ import annotations

# ====== Internal Project Imports ======
from shared_libs.pipelines.secrets import BlobSecrets

# ====== Local Project Imports ======
from ..manifest import CollectionContractModel


class ImportedSecrets:
    """Blank the redaction markers of a bundle contract and list the secrets to re-enter."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ImportedSecrets is a static-only class and cannot be instantiated.")

    @staticmethod
    def clear(contract: CollectionContractModel) -> tuple[CollectionContractModel, list[str]]:
        """
        Return the contract with every masked secret blanked, and the labels of those secrets.

        Args:
            contract (CollectionContractModel): The bundle's collection contract.

        Returns:
            tuple[CollectionContractModel, list[str]]: A copy whose pipeline and search blobs hold no
            marker, and the blanked secrets as ``pipeline.<node>.<field>`` / ``search.<node>.<field>``.
        """
        # 1. Blank the markers of both graph blobs (each a deep copy; the input is not mutated).
        pipeline, pipeline_labels = BlobSecrets.clear_masks(contract.pipeline)
        search, search_labels = BlobSecrets.clear_masks(contract.search)

        # 2. Name each blanked secret by the blob it belongs to.
        labels = [f"pipeline.{label}" for label in pipeline_labels]
        labels += [f"search.{label}" for label in search_labels]
        return contract.model_copy(update={"pipeline": pipeline, "search": search}), labels


__all__ = ["ImportedSecrets"]
