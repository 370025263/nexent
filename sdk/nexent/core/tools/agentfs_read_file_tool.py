"""AgentFS read-file tool.

Reads a file from the AgentFS sidecar over HTTP, scoped by the caller's
workspace token. The tool receives ``agentfs_url``, ``agentfs_tenant`` and
``agentfs_token`` at construction time; in the Nexent runtime these are
populated from ``AgentRunInfo.runtime_env`` by ``NexentAgent.create_local_tool``.
When runtime_env is absent (legacy agent, no workspace binding) the tool
refuses to run with a clear error message rather than leaking requests
without authentication.
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx
from pydantic import Field
from smolagents.tools import Tool

from ..utils.observer import MessageObserver
from ..utils.tools_common_message import ToolCategory, ToolSign


logger = logging.getLogger("agentfs_read_file_tool")


class AgentFSReadFileTool(Tool):
    """Read a text file from the user's AgentFS workspace."""

    name = "agentfs_read_file"
    description = (
        "Read the content of a file from the current user's AgentFS workspace. "
        "The active workspace is whatever the user picked in the chat header "
        "slide (it defines the third path segment). Always pass an absolute "
        "AgentFS path starting with /workspaces/. If you do not know the exact "
        "filename, call agentfs_list first on the workspace directory to "
        "discover it. Do NOT make up paths from the docstring example; the "
        "user_id and workspace name in the example are placeholders."
    )

    description_zh = (
        "读取当前用户 AgentFS 工作区中的文件。活动工作区由用户在聊天顶部"
        "下拉选中（决定路径第三段）。必须传以 /workspaces/ 开头的绝对路径。"
        "不知道具体文件名时，先调 agentfs_list 探索目录。"
        "不要照搬文档示例里的占位符（如 user_id），那只是示意。"
    )

    inputs = {
        "path": {
            "type": "string",
            "description": (
                "Absolute AgentFS path. Format: /workspaces/<user_id>/<agent_id>/<active_ws>/<file>. "
                "Use agentfs_list to discover the actual segments."
            ),
            "description_zh": (
                "AgentFS 绝对路径。形如 /workspaces/<user_id>/<agent_id>/<active_ws>/<文件>。"
                "如果不清楚段值，先用 agentfs_list 探索。"
            ),
        },
    }
    output_type = "string"
    category = ToolCategory.FILE.value
    tool_sign = ToolSign.FILE_OPERATION.value

    # Cap previewed content size to keep agent context manageable.
    _MAX_BYTES = 64 * 1024  # 64 KiB; larger files return truncated-with-marker

    def __init__(
        self,
        # The next three parameters are *runtime*-injected by NexentAgent
        # from AgentRunInfo.runtime_env (which itself is filled by
        # _build_agent_env from the chat request's workspace_id). They are
        # marked exclude=True so they are NOT shown in the agent editor UI
        # and NOT persisted in ToolConfig.params — users do not configure
        # them, the runtime does.
        agentfs_url: Optional[str] = Field(
            description="AgentFS sidecar URL (runtime-injected)",
            default=None, exclude=True),
        agentfs_tenant: Optional[str] = Field(
            description="Current tenant id (runtime-injected)",
            default=None, exclude=True),
        agentfs_token: Optional[str] = Field(
            description="user_token:agent_token (runtime-injected)",
            default=None, exclude=True),
        observer: MessageObserver = Field(
            description="Message observer", default=None, exclude=True),
    ):
        super().__init__()
        self.agentfs_url = agentfs_url
        self.agentfs_tenant = agentfs_tenant
        self.agentfs_token = agentfs_token
        self.observer = observer
        self.running_prompt_zh = "正在读取 AgentFS 文件..."
        self.running_prompt_en = "Reading AgentFS file..."

    def _check_runtime(self) -> Optional[str]:
        """Return an error string if runtime env is missing, else None."""
        missing = [
            n for n, v in (
                ("agentfs_url", self.agentfs_url),
                ("agentfs_tenant", self.agentfs_tenant),
                ("agentfs_token", self.agentfs_token),
            ) if not v
        ]
        if missing:
            return (
                "AgentFS runtime is not configured for this agent "
                f"(missing: {', '.join(missing)}). "
                "Ask the user to assign an active workspace when starting the chat."
            )
        return None

    def forward(self, path: str) -> str:
        err = self._check_runtime()
        if err:
            return err
        if not path.startswith("/workspaces/"):
            return (
                f"Refusing to read {path!r}: AgentFS read is scoped to "
                "/workspaces/<user_id>/<agent_id>/<name>/... paths only."
            )
        headers = {
            "X-Tenant": self.agentfs_tenant,
            "X-Token": self.agentfs_token,
        }
        try:
            with httpx.Client(
                    base_url=self.agentfs_url,
                    timeout=30,
                    headers=headers) as client:
                r = client.get("/preview", params={"path": path})
        except httpx.HTTPError as e:
            return f"AgentFS sidecar unreachable: {e}"
        if r.status_code == 404:
            return f"File not found or not accessible: {path}"
        if r.status_code == 403:
            return f"Permission denied for {path}"
        if r.status_code != 200:
            return f"AgentFS error {r.status_code}: {r.text[:200]}"
        content_bytes = r.content
        truncated = False
        if len(content_bytes) > self._MAX_BYTES:
            content_bytes = content_bytes[: self._MAX_BYTES]
            truncated = True
        try:
            text = content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return (
                f"File {path} is binary ({len(r.content)} bytes); "
                "agentfs_read_file only returns UTF-8 text."
            )
        if truncated:
            text += f"\n\n[... truncated at {self._MAX_BYTES} bytes ...]"
        return text
