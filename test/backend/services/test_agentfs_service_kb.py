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

# Stub heavy transitive dependencies before importing consts:
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

# Register real consts modules first
import consts.exceptions  # noqa: E402
import consts.const       # noqa: E402

from services import agentfs_service
from consts.exceptions import AgentFSUnavailableError, AgentFSForbiddenError, KbExistsError


# ---------------------------------------------------------------------------
# N1.1: create_kb / get_kb_info / delete_kb
# ---------------------------------------------------------------------------

@patch("services.agentfs_service.httpx.Client")
def test_create_kb_posts_and_returns(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=201, json=lambda: {"name": "k", "backend": "local"})
    out = agentfs_service.create_kb(
        tenant="t", user_token="ut",
        name="k", description="d", backend="local",
    )
    assert out["name"] == "k"
    mock.post.assert_called_once()
    args, kwargs = mock.post.call_args
    url = args[0] if args else kwargs.get("url", "")
    assert url.endswith("/kb")


@patch("services.agentfs_service.httpx.Client")
def test_create_kb_conflict_raises_kb_exists_error(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=409, text="kb exists",
        json=lambda: {"error": "kb exists"})
    with pytest.raises(KbExistsError, match="kb exists"):
        agentfs_service.create_kb(tenant="t", user_token="ut", name="k")


@patch("services.agentfs_service.httpx.Client")
def test_create_kb_bad_name_raises_plain_value_error(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=400, text="invalid name",
        json=lambda: {"error": "invalid name"})
    with pytest.raises(ValueError) as exc_info:
        agentfs_service.create_kb(tenant="t", user_token="ut", name="bad kb!")
    # Must be a plain ValueError, NOT a KbExistsError
    assert not isinstance(exc_info.value, KbExistsError)


@patch("services.agentfs_service.httpx.Client")
def test_get_kb_info_404_raises_file_not_found(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(
        status_code=404, text="not found",
        json=lambda: {"error": "not found"})
    with pytest.raises(FileNotFoundError):
        agentfs_service.get_kb_info(tenant="t", user_token="ut", name="k")


@patch("services.agentfs_service.httpx.Client")
def test_delete_kb_403_raises_forbidden(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.delete.return_value = MagicMock(
        status_code=403, text="not owner",
        json=lambda: {"error": "not owner"})
    with pytest.raises(AgentFSForbiddenError):
        agentfs_service.delete_kb(tenant="t", user_token="ut", name="k")


# ---------------------------------------------------------------------------
# N1.2: sync_kb / get_kb_status / reprocess_kb_file
# ---------------------------------------------------------------------------

@patch("services.agentfs_service.httpx.Client")
def test_sync_kb_returns_enqueued(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=202, text="",
        json=lambda: {"enqueued": 5, "status_path": "/p"})
    out = agentfs_service.sync_kb(tenant="t", user_token="ut",
                                  name="k", force=True)
    assert out["enqueued"] == 5


@patch("services.agentfs_service.httpx.Client")
def test_get_kb_status_returns_dict(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(
        status_code=200, text="",
        json=lambda: {"status": "done", "progress": 1.0})
    out = agentfs_service.get_kb_status(tenant="t", user_token="ut", name="k")
    assert out["status"] == "done"


@patch("services.agentfs_service.derive_tokens", return_value=("ut", "ag"))
@patch("services.agentfs_service.httpx.Client")
def test_reprocess_kb_file_single(mock_client_cls, mock_derive):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=202, text="",
        json=lambda: {"enqueued": 1, "status_path": "/p"})
    out = agentfs_service.reprocess_kb_file(
        tenant="t", user_id="alice", name="k",
        path="/knowledge/k/a.md",
    )
    assert out["enqueued"] == 1


# ---------------------------------------------------------------------------
# N1.3: upload_kb_file
# ---------------------------------------------------------------------------

@patch("services.agentfs_service.derive_tokens", return_value=("ut", "ag"))
@patch("services.agentfs_service.httpx.Client")
def test_upload_kb_file_targets_knowledge_path(mock_client_cls, mock_derive):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=200, text='{"uploaded": [{"path": "/knowledge/k/a.md", "size": 5}]}',
        json=lambda: {"uploaded": [{"path": "/knowledge/k/a.md", "size": 5}]})
    out = agentfs_service.upload_kb_file(
        tenant="t", user_id="alice", name="k",
        filename="a.md", content=b"hello",
        content_type="text/markdown",
    )
    assert out["uploaded"][0]["path"] == "/knowledge/k/a.md"
    args, kwargs = mock.post.call_args
    url = args[0] if args else kwargs.get("url", "")
    assert "/upload" in url
    assert "path=" in url
