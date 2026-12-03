# ====== Code Summary ======
# BlobSecrets.clear_masks — the import side of the redaction contract. A bundle's blobs carry the
# redaction marker where the source held a key; clearing blanks every marker (top level, nested, in a
# group child, legacy last-4 form included), names each one, leaves real keys and empty values alone,
# and never mutates its input.

import copy

from shared_libs.pipelines.secrets import MASK, BlobSecrets


def _blob() -> dict:
    return {
        "nodes": [
            {"id": "ctx", "family": "contextualize", "kind": "llm", "config": {"api_key": MASK}},
            {
                "id": "meta",
                "family": "metagen",
                "kind": "llm",
                "config": {
                    "api_key": "sk-live",  # gitleaks:allow
                    "targets": [{"field": "summary", "api_key": f"{MASK}abcd"}],
                },
            },
            {
                "id": "group",
                "nodes": [
                    {
                        "id": "conv",
                        "family": "converter",
                        "kind": "gotenberg",
                        "config": {"password": ""},
                    }
                ],
            },
        ]
    }


def test_clear_masks_blanks_every_marker_and_names_it() -> None:
    blob = _blob()
    original = copy.deepcopy(blob)

    cleared, labels = BlobSecrets.clear_masks(blob)

    assert labels == ["ctx.api_key", "meta.targets[summary].api_key"]
    assert cleared["nodes"][0]["config"]["api_key"] == ""
    assert cleared["nodes"][1]["config"]["targets"][0]["api_key"] == ""
    # A real key and an empty value are untouched; the input is not mutated.
    assert cleared["nodes"][1]["config"]["api_key"] == "sk-live"  # gitleaks:allow
    assert cleared["nodes"][2]["nodes"][0]["config"]["password"] == ""
    assert blob == original


def test_clear_masks_passes_non_blobs_through() -> None:
    assert BlobSecrets.clear_masks(None) == (None, [])
    assert BlobSecrets.clear_masks({}) == ({}, [])
