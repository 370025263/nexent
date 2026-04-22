"""AgentFS list-directory tool.

Lists the contents of a directory inside the user's AgentFS workspace,
returning a human-readable summary one entry per line. URL/token come from
runtime_env (see AgentFSReadFileTool docstring for details).
"""
from __future__ import annotations

import json
import logging
from typing import Optional

import httpx
from pydantic import Field
from smolagents.tools import Tool

from ..utils.observer import MessageObserver
from ..utils.tools_common_message import ToolCategory, ToolSign


logger = logging.getLogger("agentfs_list_tool")


class AgentFSListTool(Tool):
    """List directory contents inside the user's AgentFS workspace."""

    name = "agentfs_list"
    description = (
        "List the contents of a directory in the current user's AgentFS "
        "workspace. Returns one entry per line with name, type (file/dir), "
        "size, and sharing info."
    )

    description_zh = (
        "列出当前用户 AgentFS 工作区下某目录的内容。每行一条，返回名称、类型"
        "（文件/目录）、大小和共享信息。"
    )

    inputs = {
        "path": {
            "type": "string",
            "description": "Absolute AgentFS directory path, e.g. '/workspaces/alice/summarizer/notes-ws'",
            "description_zh": "AgentFS 绝对目录路径，例如 '/workspaces/alice/summarizer/notes-ws'",
        },
    }

    init_param_descriptions = {
        "agentfs_url": {
            "description": "AgentFS sidecar URL (populated at runtime)",
            "description_zh": "AgentFS sidecar URL（运行时注入）",
        },
        "agentfs_tenant": {
            "description": "Current tenant id",
            "description_zh": "当前租户 ID",
        },
        "agentfs_token": {
            "description": "user_token:agent_token",
            "description_zh": "user_token:agent_token",
        },
    }
    output_type = "string"
    category = ToolCategory.FILE.value
    tool_sign = ToolSign.FILE_OPERATION.value

    def __init__(
        self,
        agentfs_url: Optional[str] = Field(
            description="AgentFS sidecar URL", default=None),
        agentfs_tenant: Optional[str] = Field(
            description="Current tenant id", default=None),
        agentfs_token: Optional[str] = Field(
            description="user_token:agent_token", default=None),
        observer: MessageObserver = Field(
            description="Message observer", default=None, exclude=True),
    ):
        super().__init__()
        self.agentfs_url = agentfs_url
        self.agentfs_tenant = agentfs_tenant
        self.agentfs_token = agentfs_token
        self.observer = observer
        self.running_prompt_zh = "正在列目录..."
        self.running_prompt_en = "Listing AgentFS directory..."

    def _check_runtime(self) -> Optional[str]:
        if not (self.agentfs_url and self.agentfs_tenant and self.agentfs_token):
            return (
                "AgentFS runtime is not configured for this agent. "
                "Ask the user to assign an active workspace when starting the chat."
            )
        return None

    def forward(self, path: str) -> str:
        err = self._check_runtime()
        if err:
            return err
        if not path.startswith("/workspaces/"):
            return (
                f"Refusing to list {path!r}: AgentFS list is scoped to "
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
                r = client.get("/list", params={"path": path})
        except httpx.HTTPError as e:
            return f"AgentFS sidecar unreachable: {e}"
        if r.status_code == 404:
            return f"Directory not found or not accessible: {path}"
        if r.status_code == 403:
            return f"Permission denied for {path}"
        if r.status_code != 200:
            return f"AgentFS error {r.status_code}: {r.text[:200]}"
        try:
            body = r.json()
        except json.JSONDecodeError:
            return f"AgentFS returned non-JSON response: {r.text[:200]}"
        entries = body.get("entries", [])
        if not entries:
            return f"{path} is empty"
        lines = [f"{path}:"]
        for e in entries:
            kind = "dir " if e.get("is_dir") else "file"
            size = e.get("size", 0)
            shared = e.get("shared_with") or []
            shared_str = f" shared->{','.join(shared)}" if shared else ""
            owner = e.get("owner_user_id", "") or "(public)"
            lines.append(
                f"  {kind}  {e.get('name'):<40} {size:>10}B  owner={owner}{shared_str}"
            )
        return "\n".join(lines)
