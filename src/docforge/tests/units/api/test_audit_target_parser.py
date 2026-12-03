# ====== Code Summary ======
# AuditTargetParser — the pure parse of a concrete /api/v1 path into the audit row's target (type + real
# UUID): a sub-action word or a create path keeps the id None, an unrecognised path is (None, None).

from backend.libs.audit import AuditTargetParser

COLL = "11111111-1111-1111-1111-111111111111"
KEY_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def test_target_parse_collection_with_uuid(fastapi_app) -> None:
    assert AuditTargetParser.parse(f"/api/v1/collections/{COLL}/export") == ("collection", COLL)


def test_target_parse_collection_create_has_no_id(fastapi_app) -> None:
    assert AuditTargetParser.parse("/api/v1/collections") == ("collection", None)


def test_target_parse_import_subaction_is_not_an_id(fastapi_app) -> None:
    """A sub-action word ('import') is NOT a UUID → id stays None, type still recognised."""

    assert AuditTargetParser.parse("/api/v1/collections/import") == ("collection", None)


def test_target_parse_document_reingest(fastapi_app) -> None:
    doc = "99999999-9999-9999-9999-999999999999"
    assert AuditTargetParser.parse(f"/api/v1/documents/{doc}/reingest") == ("document", doc)


def test_target_parse_chunk_bulk_enabled_has_no_id(fastapi_app) -> None:
    assert AuditTargetParser.parse("/api/v1/chunks/enabled") == ("chunk", None)


def test_target_parse_job_cancel(fastapi_app) -> None:
    job = "77777777-7777-7777-7777-777777777777"
    assert AuditTargetParser.parse(f"/api/v1/jobs/{job}/cancel") == ("job", job)


def test_target_parse_api_key_rotate(fastapi_app) -> None:
    assert AuditTargetParser.parse(f"/api/v1/auth/keys/{KEY_ID}/rotate") == ("key", KEY_ID)


def test_target_parse_api_key_create_has_no_id(fastapi_app) -> None:
    assert AuditTargetParser.parse("/api/v1/auth/keys") == ("key", None)


def test_target_parse_unrecognised_is_none(fastapi_app) -> None:
    assert AuditTargetParser.parse("/api/v1/pipelines/x/edit") == (None, None)
