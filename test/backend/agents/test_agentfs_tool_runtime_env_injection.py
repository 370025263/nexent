"""Factory-level test: NexentAgent.create_local_tool injects runtime_env
into AgentFS tools.

Complements .run/live_agent_reads_workspace.py (which tests the tool
itself against a real sidecar). This test verifies the assembly seam —
given a ToolConfig that names an AgentFS tool class and a NexentAgent
constructed with runtime_env, the factory actually instantiates the tool
with AGENTFS_URL / AGENTFS_TENANT / AGENTFS_TOKEN from runtime_env rather
than from the (unreliable, stale) ToolConfig.params.
"""
from __future__ import annotations

import threading
from unittest.mock import MagicMock


def _make_observer():
    # nexent_agent.py requires isinstance(observer, MessageObserver).
    from nexent.core.utils.observer import MessageObserver
    return MessageObserver(lang="en")


def test_create_local_tool_injects_runtime_env_into_agentfs_read_file_tool():
    from nexent.core.agents.nexent_agent import NexentAgent
    from nexent.core.agents.agent_model import ToolConfig

    agent = NexentAgent(
        observer=_make_observer(),
        model_config_list=[],
        stop_event=threading.Event(),
        runtime_env={
            "AGENTFS_URL": "http://nexent-agentfs:8080",
            "AGENTFS_TENANT": "tenant-a",
            "AGENTFS_TOKEN": "USER_TOK:AGENT_TOK",
        },
    )

    cfg = ToolConfig(
        class_name="AgentFSReadFileTool",
        name="agentfs_read_file",
        description="Read a file from AgentFS",
        inputs=None,
        output_type="string",
        params={},  # empty — everything comes from runtime_env
        source="local",
    )

    tool = agent.create_local_tool(cfg)
    assert tool.agentfs_url == "http://nexent-agentfs:8080"
    assert tool.agentfs_tenant == "tenant-a"
    assert tool.agentfs_token == "USER_TOK:AGENT_TOK"
    # Observer plumbed in as well
    assert tool.observer is agent.observer


def test_create_local_tool_ignores_stale_token_in_params():
    """If a legacy ToolConfig carries a stale token in params, runtime_env
    must win — otherwise multi-user deployments could reuse each other's
    tokens."""
    from nexent.core.agents.nexent_agent import NexentAgent
    from nexent.core.agents.agent_model import ToolConfig

    agent = NexentAgent(
        observer=_make_observer(),
        model_config_list=[],
        stop_event=threading.Event(),
        runtime_env={
            "AGENTFS_URL": "http://nexent-agentfs:8080",
            "AGENTFS_TENANT": "tenant-good",
            "AGENTFS_TOKEN": "GOOD_U:GOOD_A",
        },
    )
    cfg = ToolConfig(
        class_name="AgentFSReadFileTool",
        name="agentfs_read_file",
        description="Read a file from AgentFS",
        inputs=None,
        output_type="string",
        params={
            # These SHOULD be ignored — they are from someone else's run
            "agentfs_url": "http://attacker:1234",
            "agentfs_tenant": "tenant-evil",
            "agentfs_token": "EVIL_U:EVIL_A",
        },
        source="local",
    )
    tool = agent.create_local_tool(cfg)
    assert tool.agentfs_tenant == "tenant-good", \
        "runtime_env must override ToolConfig.params for AgentFS credentials"
    assert tool.agentfs_token == "GOOD_U:GOOD_A"


def test_create_local_tool_with_no_runtime_env_passes_none_triple():
    """Legacy agent without runtime_env still creates the tool object
    (tool then fails loudly at forward() time)."""
    from nexent.core.agents.nexent_agent import NexentAgent
    from nexent.core.agents.agent_model import ToolConfig

    agent = NexentAgent(
        observer=_make_observer(),
        model_config_list=[],
        stop_event=threading.Event(),
        # No runtime_env -> falls through to default {}
    )
    cfg = ToolConfig(
        class_name="AgentFSListTool",
        name="agentfs_list",
        description="List AgentFS dir",
        inputs=None,
        output_type="string",
        params={},
        source="local",
    )
    tool = agent.create_local_tool(cfg)
    assert tool.agentfs_url is None
    assert tool.agentfs_tenant is None
    assert tool.agentfs_token is None
    out = tool.forward("/workspaces/x/y/z")
    assert "runtime is not configured" in out.lower()
