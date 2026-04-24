import sys
import os
import pytest
import httpx
from unittest.mock import patch, MagicMock

# Ensure project root and backend are on the path BEFORE any imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../'))
backend_dir = os.path.join(project_root, 'backend')
for p in (project_root, backend_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# agentfs_service has no database, minio, or elasticsearch imports.
# We only need to stub modules that are pulled in transitively via consts.
# Stub heavy transitive dependencies before importing consts:
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

# Now import consts first so the real exception/const modules register in sys.modules
import consts.exceptions  # noqa: E402 - registers real module
import consts.const  # noqa: E402 - registers real module

# Import the service and exceptions (real, not mocked)
from services import agentfs_service
from consts.exceptions import AgentFSUnavailableError, AgentFSForbiddenError


@patch("services.agentfs_service.httpx.Client")
def test_derive_tokens_happy_path(mock_client_cls):
    """Derive tokens succeeds when sidecar returns 200 for both calls."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.side_effect = [
        MagicMock(status_code=200, json=lambda: {"user_token": "ut"}),
        MagicMock(status_code=200, json=lambda: {"agent_token": "at", "expires_at": 0}),
    ]
    agentfs_service._USER_TOKEN_CACHE.clear()
    ut, at = agentfs_service.derive_tokens(
        tenant="t1", user_id="u1",
        paths=[{"path": "/workspaces/u1/ws1", "mode": "write"}],
        expires_in=60,
    )
    assert ut == "ut"
    assert at == "at"


@patch("services.agentfs_service.httpx.Client")
def test_derive_tokens_sidecar_down(mock_client_cls):
    """ConnectError during token/new raises AgentFSUnavailableError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.side_effect = httpx.ConnectError("refused")
    agentfs_service._USER_TOKEN_CACHE.clear()
    with pytest.raises(AgentFSUnavailableError):
        agentfs_service.derive_tokens(
            tenant="t1", user_id="u1",
            paths=[], expires_in=None,
        )


@patch("services.agentfs_service.httpx.Client")
def test_spawn_forbidden_maps_to_forbidden_error(mock_client_cls):
    """403 from token/spawn raises AgentFSForbiddenError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.side_effect = [
        MagicMock(status_code=200, json=lambda: {"user_token": "ut"}),
        MagicMock(status_code=403, json=lambda: {"error": "exceeds parent"}),
    ]
    agentfs_service._USER_TOKEN_CACHE.clear()
    with pytest.raises(AgentFSForbiddenError):
        agentfs_service.derive_tokens(
            tenant="t1", user_id="u1",
            paths=[{"path": "/", "mode": "write"}], expires_in=None,
        )


@patch("services.agentfs_service.httpx.Client")
def test_kb_search_passthrough(mock_client_cls):
    """kb_search returns the JSON body from sidecar on 200."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(status_code=200, json=lambda: {
        "query": "q", "total": 1, "hits": []})
    r = agentfs_service.kb_search(tenant="t1", user_token="ut",
                                  kb_names=["x"], query="q", top_k=5)
    assert r["total"] == 1


@patch("services.agentfs_service.httpx.Client")
def test_user_token_cache_hits_twice(mock_client_cls):
    """Second call to _user_token reuses the cached value without hitting httpx."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(status_code=200, json=lambda: {"user_token": "ut_cached"})
    agentfs_service._USER_TOKEN_CACHE.clear()
    t1 = agentfs_service._user_token("t1", "u1")
    t2 = agentfs_service._user_token("t1", "u1")
    assert t1 == t2 == "ut_cached"
    # Second call must not hit httpx
    assert mock.post.call_count == 1


@patch("services.agentfs_service._scoped_agent_token", return_value="ut:at")
@patch("services.agentfs_service.httpx.Client")
def test_list_files_returns_entries(mock_client_cls, mock_scoped):
    """list_files returns the entries array from sidecar on 200."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=200, json=lambda: {
        "entries": [{"name": "note.md", "size": 10}]})
    entries = agentfs_service.list_files(
        tenant="t1", user_id="u1", path="/workspaces/u1/ws1")
    assert len(entries) == 1
    assert entries[0]["name"] == "note.md"
    mock_scoped.assert_called_once_with(
        tenant="t1", user_id="u1",
        path="/workspaces/u1/ws1", need_write=False)


@patch("services.agentfs_service._scoped_agent_token", return_value="ut:at")
@patch("services.agentfs_service.httpx.Client")
def test_grant_404_maps_to_file_not_found(mock_client_cls, mock_scoped):
    """404 from /grant raises built-in FileNotFoundError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=404, json=lambda: {"error": "path not found"})
    with pytest.raises(FileNotFoundError):
        agentfs_service.grant(tenant="t1", user_id="u1",
                              path="/nope", grantee_user_id="u2",
                              mode="read", expires_in=None)


@patch("services.agentfs_service.httpx.Client")
def test_create_workspace_409_maps_to_value_error(mock_client_cls):
    """409 from POST /workspaces raises ValueError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(
        status_code=409, json=lambda: {"error": "workspace exists"})
    with pytest.raises(ValueError):
        agentfs_service.create_workspace(tenant="t1", user_token="ut",
                                         name="dup")


@patch("services.agentfs_service.httpx.Client")
def test_list_workspaces_returns_list(mock_client_cls):
    """list_workspaces returns the workspaces array from sidecar."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=200, json=lambda: {
        "workspaces": [{"name": "ws1"}]})
    result = agentfs_service.list_workspaces(tenant="t1", user_token="ut")
    assert len(result) == 1
    assert result[0]["name"] == "ws1"


@patch("services.agentfs_service.httpx.Client")
def test_delete_workspace_404_maps_to_file_not_found(mock_client_cls):
    """404 from DELETE /workspaces raises built-in FileNotFoundError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.request.return_value = MagicMock(status_code=404)
    with pytest.raises(FileNotFoundError):
        agentfs_service.delete_workspace(tenant="t1", user_token="ut",
                                         user_id="u1", name="ws1")


@patch("services.agentfs_service.httpx.Client")
def test_list_kbs_unavailable(mock_client_cls):
    """Non-200 from /kb raises AgentFSUnavailableError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=503, text="down")
    with pytest.raises(AgentFSUnavailableError):
        agentfs_service.list_kbs(tenant="t1", user_token="ut")


@patch("services.agentfs_service._scoped_agent_token", return_value="ut:at")
@patch("services.agentfs_service.httpx.Client")
def test_revoke_403_maps_to_forbidden(mock_client_cls, mock_scoped):
    """403 from /revoke raises AgentFSForbiddenError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.return_value = MagicMock(status_code=403)
    with pytest.raises(AgentFSForbiddenError):
        agentfs_service.revoke(tenant="t1", user_id="u1",
                               path="/x", grantee_user_id="u2")


@patch("services.agentfs_service._scoped_agent_token", return_value="ut:at")
@patch("services.agentfs_service.httpx.Client")
def test_share_ls_returns_grants(mock_client_cls, mock_scoped):
    """share_ls returns the grants array on 200."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=200, json=lambda: {
        "grants": [{"grantee": "u2", "mode": "read"}]})
    grants = agentfs_service.share_ls(tenant="t1", user_id="u1", path="/p")
    assert grants[0]["grantee"] == "u2"


@patch("services.agentfs_service.httpx.Client")
def test_kb_search_as_user_acquires_token_and_delegates(mock_client_cls):
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.post.side_effect = [
        MagicMock(status_code=200, json=lambda: {"user_token": "ut"}),
        MagicMock(status_code=200, json=lambda: {"query": "q", "total": 0, "hits": []}),
    ]
    agentfs_service._USER_TOKEN_CACHE.clear()
    r = agentfs_service.kb_search_as_user(
        tenant="t1", user_id="u1",
        kb_names=["x"], query="q", top_k=5,
    )
    assert r["total"] == 0
    # First POST is /token/new, second is /kb/search
    assert mock.post.call_count == 2


@patch("services.agentfs_service.httpx.Client")
def test_get_file_meta_returns_meta_list(mock_client_cls):
    """get_file_meta returns the meta list from sidecar on 200."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"meta": [{"path": "/workspaces/u1/ws1/f.txt", "size": 42}]},
    )
    result = agentfs_service.get_file_meta(
        tenant="t1", user_token="ut",
        paths=["/workspaces/u1/ws1/f.txt"],
    )
    assert len(result) == 1
    assert result[0]["size"] == 42


def test_get_file_meta_empty_paths_returns_empty():
    """get_file_meta with empty path list returns [] without calling sidecar."""
    result = agentfs_service.get_file_meta(
        tenant="t1", user_token="ut", paths=[])
    assert result == []


@patch("services.agentfs_service.httpx.Client")
def test_get_file_meta_unavailable_raises(mock_client_cls):
    """Non-200 from /files/meta raises AgentFSUnavailableError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=503, text="down")
    with pytest.raises(AgentFSUnavailableError):
        agentfs_service.get_file_meta(
            tenant="t1", user_token="ut",
            paths=["/workspaces/u1/ws1/f.txt"],
        )


@patch("services.agentfs_service.derive_tokens", return_value=("ut", "at"))
def test_scoped_agent_token_workspace_path(mock_derive):
    """_scoped_agent_token scopes to the 3-segment workspace prefix."""
    tok = agentfs_service._scoped_agent_token(
        tenant="t1", user_id="u1",
        path="/workspaces/u1/ws1/subdir/file.md",
        need_write=False,
    )
    assert tok == "ut:at"
    mock_derive.assert_called_once_with(
        tenant="t1", user_id="u1",
        paths=[{"path": "/workspaces/u1/ws1", "mode": "read"}],
        expires_in=60,
    )


@patch("services.agentfs_service.derive_tokens", return_value=("ut", "at"))
def test_scoped_agent_token_write_mode(mock_derive):
    """_scoped_agent_token uses write mode when need_write=True."""
    agentfs_service._scoped_agent_token(
        tenant="t1", user_id="u1",
        path="/workspaces/u1/ws1",
        need_write=True,
    )
    mock_derive.assert_called_once_with(
        tenant="t1", user_id="u1",
        paths=[{"path": "/workspaces/u1/ws1", "mode": "write"}],
        expires_in=60,
    )


@patch("services.agentfs_service.derive_tokens", return_value=("ut", "at"))
def test_scoped_agent_token_non_workspace_path(mock_derive):
    """_scoped_agent_token uses the raw path for non-workspace paths."""
    agentfs_service._scoped_agent_token(
        tenant="t1", user_id="u1",
        path="/knowledge/docs",
        need_write=False,
    )
    mock_derive.assert_called_once_with(
        tenant="t1", user_id="u1",
        paths=[{"path": "/knowledge/docs", "mode": "read"}],
        expires_in=60,
    )


def test_build_agent_env_expands_grants_into_paths(monkeypatch):
    from services import agent_service

    monkeypatch.setattr(agent_service.agentfs_service, "_user_token",
                        lambda t, u: "fake-user-tok")
    monkeypatch.setattr(agent_service.agentfs_service, "share_in",
                        lambda **kw: [{"path": "/workspaces/alice/demo/note.md",
                                       "mode": "read"}])
    captured = {}

    def fake_derive(*, tenant, user_id, paths, expires_in):
        captured["paths"] = paths
        return ("u", "a")

    monkeypatch.setattr(agent_service.agentfs_service, "derive_tokens", fake_derive)

    class _AgentCfg:
        workspace = None

    env = agent_service._build_agent_env(
        user_id="bob", agent_id="x",
        workspace_id="my_ws", agent_config=_AgentCfg(), tenant="t")
    assert env["AGENTFS_URL"]
    paths_set = {p["path"] for p in captured["paths"]}
    assert "/workspaces/bob/my_ws" in paths_set
    assert "/workspaces/alice/demo/note.md" in paths_set
    # Critical: no umbrella anymore
    assert "/workspaces" not in paths_set
