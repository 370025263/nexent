import sys
import os
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

# Ensure project root and backend are on the path BEFORE any imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../'))
backend_dir = os.path.join(project_root, 'backend')
for p in (project_root, backend_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# ---------------------------------------------------------------------------
# Stub heavy transitive dependencies BEFORE importing agent_service.
#
# IMPORTANT: Do NOT stub httpx or services.agentfs_service here — those are
# used by test_agentfs_service.py which may share the same process.  The
# agentfs_service module itself has no heavy deps, so we let it load normally.
# The @patch decorator handles replacing it inside agent_service at test time.
# ---------------------------------------------------------------------------

# nexent package stubs
for _mod in ('nexent', 'nexent.core', 'nexent.core.agents',
             'nexent.core.agents.agent_model', 'nexent.core.agents.run_agent',
             'nexent.memory', 'nexent.memory.memory_service',
             'nexent.storage', 'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config',
             'nexent.monitor', 'nexent.monitor.monitoring'):
    sys.modules.setdefault(_mod, MagicMock())

# External library stubs (boto3/elasticsearch/supabase — heavy C extensions)
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase', 'sqlalchemy'):
    sys.modules.setdefault(_mod, MagicMock())

# jinja2 stub
sys.modules.setdefault('jinja2', MagicMock())

# fastapi stubs
sys.modules.setdefault('fastapi', MagicMock())
sys.modules.setdefault('fastapi.responses', MagicMock())

# consts.model uses EmailStr which requires optional email-validator package;
# stub it to decouple this test from that optional dep
sys.modules.setdefault('consts.model', MagicMock())

# Database stubs
for _mod in ('database', 'database.agent_db', 'database.tool_db',
             'database.remote_mcp_db', 'database.agent_version_db',
             'database.group_db', 'database.user_tenant_db',
             'database.model_management_db', 'database.skill_db',
             'database.a2a_agent_db', 'database.client'):
    sys.modules.setdefault(_mod, MagicMock())

# Agents stubs
for _mod in ('agents', 'agents.create_agent_info', 'agents.agent_run_manager',
             'agents.preprocess_manager'):
    sys.modules.setdefault(_mod, MagicMock())

# Utils stubs
for _mod in ('utils', 'utils.auth_utils', 'utils.memory_utils',
             'utils.thread_utils', 'utils.str_utils', 'utils.config_utils',
             'utils.prompt_template_utils', 'utils.llm_utils',
             'utils.monitoring'):
    sys.modules.setdefault(_mod, MagicMock())

# Stub other services that agent_service imports at module level.
# Note: we use setdefault so we do NOT overwrite services.agentfs_service if it
# was already registered by another test file — overwriting it would break the
# @patch target lookup in test_agentfs_service.py.
for _mod in ('services.conversation_management_service',
             'services.memory_config_service',
             'services.agent_version_service'):
    sys.modules.setdefault(_mod, MagicMock())

# Now import real consts (no heavy deps once consts.model is stubbed)
import consts.exceptions  # noqa: E402
import consts.const       # noqa: E402

# Import agent_service so its module object is available and @patch can find it
import services.agent_service  # noqa: E402
sys.modules.setdefault('services.agent_service', services.agent_service)


@patch("services.agent_service.agentfs_service")
def test_build_env_with_workspace(mock_svc):
    from services.agent_service import _build_agent_env
    mock_svc.derive_tokens.return_value = ("ut", "at")

    ws_path = MagicMock()
    ws_path.model_dump = MagicMock(return_value={
        "path": "/workspaces/{user_id}/{agent_id}/{active_ws}",
        "mode": "write",
    })
    ws = MagicMock()
    ws.required = True
    ws.paths = [ws_path]
    agent_config = MagicMock()
    agent_config.workspace = ws

    env = _build_agent_env(user_id="u1", agent_id="a1",
                           workspace_id="ws1", agent_config=agent_config,
                           tenant="t1")
    assert env["AGENTFS_TENANT"] == "t1"
    assert env["AGENTFS_TOKEN"] == "ut:at"
    # Interpolation took effect in the paths passed to derive_tokens
    call_kwargs = mock_svc.derive_tokens.call_args.kwargs
    assert call_kwargs["paths"][0]["path"] == "/workspaces/u1/a1/ws1"


def test_build_env_legacy_agent_no_workspace_empty_dict():
    from services.agent_service import _build_agent_env
    agent_config = MagicMock()
    agent_config.workspace = None
    env = _build_agent_env(user_id="u1", agent_id="a1",
                           workspace_id=None, agent_config=agent_config,
                           tenant="t1")
    assert "AGENTFS_TOKEN" not in env
    assert env == {}


def test_build_env_workspace_not_required_empty_dict():
    from services.agent_service import _build_agent_env
    ws = MagicMock()
    ws.required = False
    ws.paths = []
    agent_config = MagicMock()
    agent_config.workspace = ws
    env = _build_agent_env(user_id="u1", agent_id="a1",
                           workspace_id=None, agent_config=agent_config,
                           tenant="t1")
    assert env == {}
