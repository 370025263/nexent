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

# Stub heavy transitive dependencies before importing consts or any backend module.
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase', 'jwt',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

# Mock auth_utils to avoid transitive chain (jwt, supabase, database.*)
_auth_utils_mock = MagicMock()
_auth_utils_mock.get_current_user_id = MagicMock(return_value=("alice", "default"))
sys.modules['utils.auth_utils'] = _auth_utils_mock

# Register real consts modules so the app has proper constants/exceptions
import consts.exceptions  # noqa: E402
import consts.const       # noqa: E402

from fastapi import FastAPI
from fastapi.testclient import TestClient
from apps.agentfs_app import router
from consts.exceptions import AgentFSUnavailableError, AgentFSForbiddenError, KbExistsError


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# create_kb route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_create_kb_route_returns_201(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.create_kb.return_value = {
        "name": "k", "backend": "local",
        "path": "/knowledge/k",
        "created_at": 1, "created_by": "alice",
        "file_count": 0,
    }
    r = client.post("/agentfs/kb", json={"name": "k", "backend": "local"},
                    headers={"Authorization": "Bearer fake"})
    assert r.status_code == 201
    assert r.json()["name"] == "k"


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_create_kb_conflict_returns_409(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.create_kb.side_effect = KbExistsError("kb exists")
    r = client.post("/agentfs/kb", json={"name": "dup", "backend": "local"},
                    headers={"Authorization": "Bearer fake"})
    assert r.status_code == 409


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_create_kb_bad_name_returns_400(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.create_kb.side_effect = ValueError("invalid name")
    r = client.post("/agentfs/kb", json={"name": "bad kb!", "backend": "local"},
                    headers={"Authorization": "Bearer fake"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# get_kb route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_get_kb_404(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.get_kb_info.side_effect = FileNotFoundError("nope")
    r = client.get("/agentfs/kb/nope",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 404


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_get_kb_happy(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.get_kb_info.return_value = {"name": "k", "backend": "local"}
    r = client.get("/agentfs/kb/k",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert r.json()["name"] == "k"


# ---------------------------------------------------------------------------
# delete_kb route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_delete_kb_forbidden_returns_403(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("bob", "default")
    mock_ut.return_value = "ut"
    mock_svc.delete_kb.side_effect = AgentFSForbiddenError("not owner")
    r = client.delete("/agentfs/kb/owned",
                      headers={"Authorization": "Bearer fake"})
    assert r.status_code == 403


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_delete_kb_happy_returns_204(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.delete_kb.return_value = None
    r = client.delete("/agentfs/kb/k",
                      headers={"Authorization": "Bearer fake"})
    assert r.status_code == 204


# ---------------------------------------------------------------------------
# sync_kb route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_sync_kb_returns_202(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.sync_kb.return_value = {"enqueued": 3, "status_path": "/p"}
    r = client.post("/agentfs/kb/sync", json={"name": "k"},
                    headers={"Authorization": "Bearer fake"})
    assert r.status_code == 202
    assert r.json()["enqueued"] == 3


# ---------------------------------------------------------------------------
# kb_status route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_kb_status_happy(mock_user, mock_ut, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_ut.return_value = "ut"
    mock_svc.get_kb_status.return_value = {"status": "done", "progress": 1.0}
    r = client.get("/agentfs/kb/k/status",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert r.json()["status"] == "done"


# ---------------------------------------------------------------------------
# reprocess route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app.get_current_user_id")
def test_reprocess_kb_returns_202(mock_user, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_svc.reprocess_kb_file.return_value = {"enqueued": 1, "status_path": "/p"}
    r = client.post("/agentfs/kb/k/reprocess",
                    json={"path": "/knowledge/k/a.md"},
                    headers={"Authorization": "Bearer fake"})
    assert r.status_code == 202
    assert r.json()["enqueued"] == 1


# ---------------------------------------------------------------------------
# upload route
# ---------------------------------------------------------------------------

@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app.get_current_user_id")
def test_kb_file_upload_happy(mock_user, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_svc.upload_kb_file.return_value = {
        "uploaded": [{"path": "/knowledge/k/a.md", "size": 5}]}
    r = client.post(
        "/agentfs/kb/k/files/upload",
        files={"file": ("a.md", b"hello", "text/markdown")},
        headers={"Authorization": "Bearer fake"},
    )
    assert r.status_code == 200
    assert r.json()["uploaded"][0]["path"] == "/knowledge/k/a.md"


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app.get_current_user_id")
def test_kb_file_upload_forbidden_returns_403(mock_user, mock_svc, client):
    mock_user.return_value = ("alice", "default")
    mock_svc.upload_kb_file.side_effect = AgentFSForbiddenError("denied")
    r = client.post(
        "/agentfs/kb/k/files/upload",
        files={"file": ("a.md", b"hello", "text/markdown")},
        headers={"Authorization": "Bearer fake"},
    )
    assert r.status_code == 403
