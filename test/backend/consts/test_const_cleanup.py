"""Regression guard for the 2026-04-24 const.py cleanup."""
import importlib


def test_agentfs_tokens_present():
    from backend.consts import const
    assert hasattr(const, "AGENTFS_URL")
    assert hasattr(const, "AGENTFS_API_KEY")
    assert hasattr(const, "AGENTFS_ADMIN_TOKEN")


def test_legacy_symbols_removed():
    mod = importlib.reload(__import__("backend.consts.const", fromlist=["x"]))
    # Definitely gone (DataMate is fully removed):
    for legacy in ("DATAMATE_URL", "DATAMATE_API_KEY", "VectorDatabaseType.DATAMATE"):
        assert not hasattr(mod, legacy), f"{legacy} must be removed"
    # ELASTICSEARCH_REQUEST_TIMEOUT removed (was unused outside const.py):
    assert not hasattr(mod, "ELASTICSEARCH_REQUEST_TIMEOUT"), \
        "ELASTICSEARCH_REQUEST_TIMEOUT must be removed (zero external callers)"


def test_mem0_still_has_es_credentials():
    """ES_HOST/ES_API_KEY must stay for mem0 — guard against over-eager removal."""
    from backend.consts import const
    assert hasattr(const, "ES_HOST"), \
        "ES_HOST must remain for mem0 (see vectordatabase_service.get_vector_db_core)"
    assert hasattr(const, "ES_API_KEY"), "ES_API_KEY must remain for mem0"
