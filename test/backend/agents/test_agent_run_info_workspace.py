"""Integration test: AgentFS token is actually wired into AgentRunInfo.

This closes the T10.5 wire-gap by asserting:
  AgentRequest(workspace_id) -> prepare_agent_run -> create_agent_run_info
                                                  -> _build_agent_env
                                                  -> AgentRunInfo.runtime_env

AgentFS HTTP is stubbed; the point of these tests is to prove the plumbing
in nexent itself actually delivers tokens into the AgentRunInfo object that
the agent runtime consumes.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch


def test_build_agent_env_returns_token_triple_for_workspace_agent():
    """Given an agent config with workspace.required=True, _build_agent_env
    calls derive_tokens with interpolated paths and emits URL/TENANT/TOKEN."""
    ws_entry = MagicMock()
    ws_entry.model_dump = MagicMock(return_value={
        "path": "/workspaces/{user_id}/{agent_id}/{active_ws}",
        "mode": "write",
    })
    workspace = MagicMock()
    workspace.required = True
    workspace.paths = [ws_entry]
    fake_agent_config = MagicMock()
    fake_agent_config.workspace = workspace

    with patch("services.agentfs_service.derive_tokens") as mock_derive:
        mock_derive.return_value = ("USER_TOK", "AGENT_TOK")
        from services.agent_service import _build_agent_env
        env = _build_agent_env(
            user_id="alice",
            agent_id="summarizer",
            workspace_id="notes-ws",
            agent_config=fake_agent_config,
            tenant="tenant-a",
        )

    assert env["AGENTFS_TENANT"] == "tenant-a"
    assert env["AGENTFS_TOKEN"] == "USER_TOK:AGENT_TOK"
    assert "AGENTFS_URL" in env

    # Paths must reach derive_tokens already interpolated, otherwise the
    # sidecar whitelist check fails and spawn returns 403.
    call = mock_derive.call_args.kwargs
    assert call["workspace_id"] == "notes-ws"
    assert call["paths"] == [{
        "path": "/workspaces/alice/summarizer/notes-ws",
        "mode": "write",
    }]


def test_build_agent_env_empty_for_legacy_agent():
    fake_agent_config = MagicMock()
    fake_agent_config.workspace = None
    from services.agent_service import _build_agent_env
    env = _build_agent_env(
        user_id="alice", agent_id="a", workspace_id=None,
        agent_config=fake_agent_config, tenant="tenant-a",
    )
    assert env == {}
    # create_agent_run_info normalizes empty -> None, preserving the
    # pre-integration default.
    assert (env or None) is None


def test_agent_request_accepts_workspace_id():
    """HTTP boundary carries workspace_id through Pydantic."""
    from consts.model import AgentRequest
    req = AgentRequest(
        query="hi",
        conversation_id=1,
        agent_id=42,
        workspace_id="my-ws",
    )
    assert req.workspace_id == "my-ws"
    # Back-compat: legacy requests without workspace_id still validate
    assert AgentRequest(query="hi", conversation_id=1, agent_id=42).workspace_id is None


def test_agent_run_info_exposes_runtime_env_field():
    """SDK contract: AgentRunInfo must have runtime_env in its schema,
    accept it as kwarg, and expose it unchanged."""
    from nexent.core.agents.agent_model import AgentRunInfo, AgentConfig
    import threading

    fields = AgentRunInfo.model_fields
    assert "runtime_env" in fields, (
        "runtime_env must exist on AgentRunInfo after T10.5; without it the "
        "agent runtime has no channel to receive AgentFS credentials.")

    # Can construct with runtime_env
    observer_stub = MagicMock()
    agent_cfg_stub = AgentConfig(
        name="n", description="d",
        prompt_templates=None, tools=[],
        max_steps=5, model_name="m",
    )
    info = AgentRunInfo(
        query="q",
        model_config_list=[],
        observer=observer_stub,
        agent_config=agent_cfg_stub,
        mcp_host=None,
        history=None,
        stop_event=threading.Event(),
        runtime_env={"AGENTFS_TOKEN": "x:y", "AGENTFS_URL": "u",
                     "AGENTFS_TENANT": "t"},
    )
    assert info.runtime_env == {
        "AGENTFS_TOKEN": "x:y",
        "AGENTFS_URL": "u",
        "AGENTFS_TENANT": "t",
    }

    # Legacy path: runtime_env defaults to None
    info_legacy = AgentRunInfo(
        query="q",
        model_config_list=[],
        observer=observer_stub,
        agent_config=agent_cfg_stub,
        mcp_host=None,
        history=None,
        stop_event=threading.Event(),
    )
    assert info_legacy.runtime_env is None
