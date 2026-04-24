import sys
import os
from unittest.mock import patch, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Ensure project root and backend are on the path BEFORE any imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../'))
backend_dir = os.path.join(project_root, 'backend')
for p in (project_root, backend_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# agentfs_app imports: agentfs_service, auth_utils, consts.exceptions, consts.const, httpx, fastapi.
# Stub heavy transitive dependencies before importing consts or any backend module.
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase', 'jwt',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

# auth_utils pulls in jwt, supabase, database.user_tenant_db, database.token_db.
# Mock it entirely to avoid the transitive chain.
_auth_utils_mock = MagicMock()
_auth_utils_mock.get_current_user_id = MagicMock(return_value=("default_user", "default_tenant"))
sys.modules['utils.auth_utils'] = _auth_utils_mock

# Import real consts modules so the app has proper constants and exceptions
import consts.exceptions  # noqa: registers real module in sys.modules
import consts.const  # noqa: registers real module in sys.modules

# Import after mocks are set up
from apps.agentfs_app import router
from consts.exceptions import AgentFSUnavailableError, AgentFSForbiddenError


@pytest.fixture
def client():
    """Return a TestClient with only the agentfs router mounted."""
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_list_workspaces_happy(mock_user, mock_ut, mock_svc, client):
    """GET /agentfs/workspaces returns 200 with workspaces list."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.list_workspaces.return_value = [
        {"user_id": "u1", "name": "ws1",
         "path": "/workspaces/u1/ws1", "owner": "u1",
         "created_at": 0, "size_bytes": 0}
    ]
    r = client.get("/agentfs/workspaces",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert len(r.json()["workspaces"]) == 1


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_sidecar_down_returns_503(mock_user, mock_ut, mock_svc, client):
    """AgentFSUnavailableError maps to HTTP 503."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.list_workspaces.side_effect = AgentFSUnavailableError("refused")
    r = client.get("/agentfs/workspaces",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 503


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_create_workspace_conflict_returns_409(mock_user, mock_ut, mock_svc, client):
    """ValueError from service maps to HTTP 409."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.create_workspace.side_effect = ValueError("exists")
    r = client.post("/agentfs/workspaces",
                    headers={"Authorization": "Bearer fake"},
                    json={"name": "ws1"})
    assert r.status_code == 409


@patch("apps.agentfs_app.get_current_user_id")
def test_unauthorized_token_returns_401(mock_user, client):
    """UnauthorizedError from get_current_user_id maps to HTTP 401."""
    from consts.exceptions import UnauthorizedError
    mock_user.side_effect = UnauthorizedError("bad token")
    r = client.get("/agentfs/workspaces",
                   headers={"Authorization": "Bearer bad"})
    assert r.status_code == 401


@patch("apps.agentfs_app.get_current_user_id")
def test_delete_workspace_non_owner_403(mock_user, client):
    """Deleting a workspace owned by another user returns 403 without touching service."""
    mock_user.return_value = ("u1", "tenant1")  # caller is u1, path says u2
    r = client.delete("/agentfs/workspaces/u2/ws1",
                      headers={"Authorization": "Bearer fake"})
    assert r.status_code == 403


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_grant_forbidden_maps_to_403(mock_user, mock_ut, mock_svc, client):
    """AgentFSForbiddenError from grant maps to HTTP 403."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.grant.side_effect = AgentFSForbiddenError("not owner")
    r = client.post("/agentfs/files/grant",
                    headers={"Authorization": "Bearer fake"},
                    json={"path": "/x", "grantee_user_id": "u2",
                          "mode": "read"})
    assert r.status_code == 403


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_kb_search_happy(mock_user, mock_ut, mock_svc, client):
    """POST /agentfs/kb/search returns 200 with search results."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.kb_search.return_value = {"query": "q", "total": 0, "hits": []}
    r = client.post("/agentfs/kb/search",
                    headers={"Authorization": "Bearer fake"},
                    json={"kb_names": ["x"], "query": "q"})
    assert r.status_code == 200
    assert r.json()["total"] == 0


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_files_list_not_found_returns_404(mock_user, mock_ut, mock_svc, client):
    """FileNotFoundError from list_files maps to HTTP 404."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.list_files.side_effect = FileNotFoundError("/bad/path")
    r = client.get("/agentfs/files/list?path=/bad/path",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 404


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_revoke_happy(mock_user, mock_ut, mock_svc, client):
    """POST /agentfs/files/revoke returns 200 with revoked=True."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.revoke.return_value = None
    r = client.post("/agentfs/files/revoke",
                    headers={"Authorization": "Bearer fake"},
                    json={"path": "/x", "grantee_user_id": "u2"})
    assert r.status_code == 200
    assert r.json()["revoked"] is True


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_list_kbs_happy(mock_user, mock_ut, mock_svc, client):
    """GET /agentfs/kb returns 200 with kbs list."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.list_kbs.return_value = [{"name": "kb1"}]
    r = client.get("/agentfs/kb",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert len(r.json()["kbs"]) == 1


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_share_ls_forbidden_returns_403(mock_user, mock_ut, mock_svc, client):
    """AgentFSForbiddenError from share_ls maps to HTTP 403."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.share_ls.side_effect = AgentFSForbiddenError("not owner")
    r = client.get("/agentfs/files/share_ls?path=/x",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 403


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_share_in_happy(mock_user, mock_ut, mock_svc, client):
    """GET /agentfs/files/share_in returns 200 with shared list."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.share_in.return_value = [{"path": "/p", "mode": "read"}]
    r = client.get("/agentfs/files/share_in",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert len(r.json()["shared"]) == 1


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_files_meta_happy(mock_user, mock_ut, mock_svc, client):
    """GET /agentfs/files/meta returns 200 with meta list."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.get_file_meta.return_value = [
        {"path": "/workspaces/u1/ws1/f.txt", "size": 42}
    ]
    r = client.get("/agentfs/files/meta?path=/workspaces/u1/ws1/f.txt",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 200
    assert r.json()["meta"][0]["size"] == 42


@patch("apps.agentfs_app.agentfs_service")
@patch("apps.agentfs_app._user_token_for")
@patch("apps.agentfs_app.get_current_user_id")
def test_files_meta_sidecar_down_returns_503(mock_user, mock_ut, mock_svc, client):
    """AgentFSUnavailableError from get_file_meta maps to HTTP 503."""
    mock_user.return_value = ("u1", "tenant1")
    mock_ut.return_value = "ut"
    mock_svc.get_file_meta.side_effect = AgentFSUnavailableError("down")
    r = client.get("/agentfs/files/meta?path=/workspaces/u1/ws1/f.txt",
                   headers={"Authorization": "Bearer fake"})
    assert r.status_code == 503
