"""
Tests verifying that KB file operations route through AgentFS (N2.4).

N2.4 requirement: list_kb_files / read_kb_file must exist in agentfs_service
and be callable; no ES/DataMate code paths should be used.
"""
import sys
import os
import pytest
from unittest.mock import MagicMock, patch

# Ensure project root and backend are on sys.path before any imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../'))
backend_dir = os.path.join(project_root, 'backend')
for p in (project_root, backend_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# Stub heavy transitive dependencies before importing any backend module.
for _mod in ('boto3', 'botocore', 'botocore.client',
             'elasticsearch', 'supabase', 'jwt',
             'nexent', 'nexent.storage',
             'nexent.storage.storage_client_factory',
             'nexent.storage.minio_config'):
    sys.modules.setdefault(_mod, MagicMock())

# Import real consts/exceptions (required by agentfs_service)
import consts.exceptions  # noqa: E402
import consts.const       # noqa: E402

from services import agentfs_service  # noqa: E402


# ---------------------------------------------------------------------------
# Tests: list_kb_files and read_kb_file exist in agentfs_service
# ---------------------------------------------------------------------------

def test_list_kb_files_function_exists():
    """list_kb_files must exist as a callable in agentfs_service (N2.4 Step 4)."""
    assert callable(getattr(agentfs_service, "list_kb_files", None)), \
        "agentfs_service.list_kb_files is missing — add it per N2.4 plan"


def test_read_kb_file_function_exists():
    """read_kb_file must exist as a callable in agentfs_service (N2.4 Step 4)."""
    assert callable(getattr(agentfs_service, "read_kb_file", None)), \
        "agentfs_service.read_kb_file is missing — add it per N2.4 plan"


@patch("services.agentfs_service.httpx.Client")
def test_list_kb_files_goes_through_agentfs(mock_client_cls):
    """list_kb_files must call the AgentFS /kb/{name}/files endpoint."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(
        status_code=200,
        json=lambda: {"files": [{"name": "a.md", "is_dir": False}]},
    )

    result = agentfs_service.list_kb_files(
        tenant="default", user_token="tok", name="my-kb", path="/"
    )

    assert result == [{"name": "a.md", "is_dir": False}]
    mock.get.assert_called_once()
    call_args = mock.get.call_args
    url_arg = call_args[0][0] if call_args[0] else ""
    assert "my-kb/files" in url_arg, \
        f"Expected URL containing 'my-kb/files', got: {url_arg}"


@patch("services.agentfs_service.httpx.Client")
def test_read_kb_file_goes_through_agentfs(mock_client_cls):
    """read_kb_file must call the AgentFS /kb/{name}/file endpoint."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=200, content=b"hello world")

    result = agentfs_service.read_kb_file(
        tenant="default", user_token="tok", name="my-kb", path="doc.md"
    )

    assert result == b"hello world"
    mock.get.assert_called_once()
    call_args = mock.get.call_args
    url_arg = call_args[0][0] if call_args[0] else ""
    assert "my-kb/file" in url_arg, \
        f"Expected URL containing 'my-kb/file', got: {url_arg}"


@patch("services.agentfs_service.httpx.Client")
def test_list_kb_files_404_raises_file_not_found(mock_client_cls):
    """list_kb_files on a non-existent KB must raise FileNotFoundError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=404, text="not found",
                                      json=lambda: {})

    with pytest.raises(FileNotFoundError):
        agentfs_service.list_kb_files(
            tenant="default", user_token="tok", name="missing-kb", path="/"
        )


@patch("services.agentfs_service.httpx.Client")
def test_read_kb_file_404_raises_file_not_found(mock_client_cls):
    """read_kb_file on a non-existent file must raise FileNotFoundError."""
    mock = MagicMock()
    mock_client_cls.return_value.__enter__.return_value = mock
    mock.get.return_value = MagicMock(status_code=404, text="not found",
                                      json=lambda: {})

    with pytest.raises(FileNotFoundError):
        agentfs_service.read_kb_file(
            tenant="default", user_token="tok", name="my-kb", path="missing.md"
        )
