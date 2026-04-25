"""Tests for scripts/migrate_kb_to_agentfs.py.

Test coverage:
  1. test_idempotent_skip_on_409 — records already migrated → skip.
  2. test_es_backed_records_patch_dir_yml — ES source triggers sentinel write.
  3. test_name_sanitization — unit test for _sanitize.
  4. test_dry_run_does_not_post — --dry-run mode logs but never hits AgentFS.
"""
import sys
import os
import importlib
import logging

import pytest
from unittest.mock import patch, MagicMock, call

# Ensure project root is on the path so that `scripts` is importable.
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

migrate_mod = importlib.import_module("scripts.migrate_kb_to_agentfs")


# ---------------------------------------------------------------------------
# Helper: a minimal knowledge record fixture
# ---------------------------------------------------------------------------

_ES_RECORD = {
    "knowledge_name": "ESKB",
    "knowledge_describe": "ES-backed knowledge base",
    "knowledge_sources": "elasticsearch",
    "tenant_id": "t1",
    "user_id": "alice",
    "index_name": "legacy_index_42",
    "embedding_model_name": "text-embedding-3-small",
}

_LOCAL_RECORD = {
    "knowledge_name": "ExistingKB",
    "knowledge_describe": "desc",
    "knowledge_sources": None,
    "tenant_id": "t1",
    "user_id": "alice",
    "index_name": None,
}

_DATAMATE_RECORD = {
    "knowledge_name": "DMKB",
    "knowledge_describe": "",
    "knowledge_sources": "datamate",
    "tenant_id": "t2",
    "user_id": "bob",
    "index_name": "dm_kb_id_99",
}


# ---------------------------------------------------------------------------
# Test 1: idempotent skip on 409
# ---------------------------------------------------------------------------

@patch.object(migrate_mod, "_user_token", return_value="ut")
@patch.object(migrate_mod, "httpx")
@patch.object(migrate_mod, "get_all_knowledge_records")
def test_idempotent_skip_on_409(get_records, httpx_mod, tok, monkeypatch, caplog):
    """When AgentFS returns 409, the record must be logged as skipped."""
    get_records.return_value = [_LOCAL_RECORD]
    resp_409 = MagicMock(status_code=409, text="kb exists")
    httpx_mod.post.return_value = resp_409
    monkeypatch.setenv("AGENTFS_URL", "http://fake:8080")

    with caplog.at_level(logging.INFO, logger="migrate_kb"):
        migrate_mod.main([])

    assert any("skip" in r.message.lower() or "already exists" in r.message
               for r in caplog.records), (
        "Expected a 'skip' / 'already exists' log line; got: "
        + str([r.message for r in caplog.records])
    )
    # _user_token must have been called (to obtain the token before the POST).
    tok.assert_called_once()


# ---------------------------------------------------------------------------
# Test 2: ES-backed records write the sentinel dir.yml file
# ---------------------------------------------------------------------------

@patch.object(migrate_mod, "_patch_dir_yml")
@patch.object(migrate_mod, "_user_token", return_value="ut")
@patch.object(migrate_mod, "httpx")
@patch.object(migrate_mod, "get_all_knowledge_records")
def test_es_backed_records_patch_dir_yml(get_records, httpx_mod, tok,
                                         patch_dir, monkeypatch):
    """ES-backed KB must trigger _patch_dir_yml with es_index set."""
    get_records.return_value = [_ES_RECORD]
    httpx_mod.post.return_value = MagicMock(
        status_code=201, text="", json=lambda: {"name": "ESKB"}
    )
    monkeypatch.setenv("AGENTFS_URL", "http://fake:8080")

    migrate_mod.main([])

    patch_dir.assert_called_once()
    _, kwargs = patch_dir.call_args
    assert kwargs["extra"]["es_index"] == "legacy_index_42", (
        f"expected es_index='legacy_index_42', got {kwargs}"
    )


# ---------------------------------------------------------------------------
# Test 3: name sanitisation
# ---------------------------------------------------------------------------

def test_name_sanitization():
    """_sanitize must replace non-slug chars with '-' and strip leading/trailing dashes."""
    assert migrate_mod._sanitize("My KB!") == "My-KB"
    assert migrate_mod._sanitize("a b") == "a-b"
    # Non-ASCII / emoji should be stripped (replaced by '-', then collapsed).
    assert migrate_mod._sanitize("\U0001f680KB") == "KB"
    # Already-safe name should be unchanged.
    assert migrate_mod._sanitize("safe-name_123") == "safe-name_123"
    # Leading/trailing bad chars should be stripped.
    assert migrate_mod._sanitize("!leading") == "leading"
    assert migrate_mod._sanitize("trailing!") == "trailing"


# ---------------------------------------------------------------------------
# Test 4: --dry-run never hits AgentFS
# ---------------------------------------------------------------------------

@patch.object(migrate_mod, "_patch_dir_yml")
@patch.object(migrate_mod, "_user_token", return_value="ut")
@patch.object(migrate_mod, "httpx")
@patch.object(migrate_mod, "get_all_knowledge_records")
def test_dry_run_does_not_post(get_records, httpx_mod, tok,
                               patch_dir, monkeypatch, caplog):
    """--dry-run mode must log intent but never call httpx.post or _patch_dir_yml."""
    get_records.return_value = [_ES_RECORD]
    monkeypatch.setenv("AGENTFS_URL", "http://fake:8080")

    with caplog.at_level(logging.INFO, logger="migrate_kb"):
        migrate_mod.main(["--dry-run"])

    # No HTTP calls must happen.
    httpx_mod.post.assert_not_called()
    patch_dir.assert_not_called()
    # _user_token must NOT be called either (dry-run skips token bootstrap).
    tok.assert_not_called()
    # A "would create" message should appear in the log.
    assert any("would create" in r.message.lower() for r in caplog.records), (
        "Expected '[dry-run] would create …' log line; got: "
        + str([r.message for r in caplog.records])
    )
