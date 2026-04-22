import sys
import os
import pytest
from unittest.mock import patch, MagicMock

# Ensure project root and backend are on the path BEFORE any imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../'))
backend_dir = os.path.join(project_root, 'backend')
for p in (project_root, backend_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# Stub heavy transitive dependencies before importing anything from the project
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

import consts.exceptions  # noqa: E402 - registers real module
import consts.const       # noqa: E402 - registers real module


@patch("services.knowledge.dispatcher.agentfs_service")
@patch("services.knowledge.dispatcher.get_kb_metadata")
def test_agentfs_fs_routes_to_sidecar(mock_meta, mock_svc):
    mock_meta.return_value = MagicMock(backend_type="agentfs-fs", name="x")
    mock_svc.kb_search_as_user.return_value = {"total": 1, "hits": [], "query": "q"}
    from services.knowledge.dispatcher import search_knowledge
    r = search_knowledge(tenant="t1", user_id="u1", kb_name="x", query="q")
    assert r["total"] == 1
    mock_svc.kb_search_as_user.assert_called_once()


@patch("services.knowledge.dispatcher.get_kb_metadata")
def test_unknown_backend_raises(mock_meta):
    mock_meta.return_value = MagicMock(backend_type="unknown-backend")
    from services.knowledge.dispatcher import search_knowledge
    from consts.exceptions import UnsupportedBackendError
    with pytest.raises(UnsupportedBackendError):
        search_knowledge(tenant="t1", user_id="u1", kb_name="x", query="q")


@patch("services.knowledge.dispatcher.get_kb_metadata")
def test_elasticsearch_backend_not_implemented_placeholder(mock_meta):
    """Existing ES path preserved but not wired in this MR."""
    mock_meta.return_value = MagicMock(backend_type="elasticsearch")
    from services.knowledge.dispatcher import search_knowledge
    with pytest.raises(NotImplementedError):
        search_knowledge(tenant="t1", user_id="u1", kb_name="x", query="q")
