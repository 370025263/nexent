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
        "List the entries of a directory in AgentFS. Returns one entry per "
        "line with name, type (file/dir), size, and sharing info. "
        "The AgentFS root '/' contains these functional top-level directories: "
        "workspace/ (personal scratch space), knowledge/ (shared knowledge base), "
        "skill/ (reusable skills), memory/ (agent memory), "
        "workspaces/ (multi-workspace storage, partitioned by user_id). "
        "Listing '/' or any of these top-level dirs is allowed and useful for "
        "discovery. "
        "IMPORTANT: The one forbidden call is listing '/workspaces/' or "
        "'/workspaces' alone — always include the user_id segment when "
        "entering the workspaces subtree, e.g. "
        "'/workspaces/<user_id>/<workspace_name>'."
    )

    description_zh = (
        "列出 AgentFS 目录内容，每行一条（名称、类型、大小、共享信息）。"
        "AgentFS 根目录 '/' 下有以下功能子目录："
        "workspace/（个人临时工作区）、knowledge/（共享知识库）、"
        "skill/（可复用技能）、memory/（agent 记忆）、"
        "workspaces/（多工作区存储，按 user_id 分区）。"
        "可以对 '/' 或上述任意顶层目录进行 list 以探索结构。"
        "【唯一禁止的调用】：直接对 '/workspaces/' 或 '/workspaces' 裸路径调用——"
        "进入 workspaces 子树时路径必须包含 user_id 段，"
        "例如 '/workspaces/<user_id>/<workspace_name>'。"
    )

    inputs = {
        "path": {
            "type": "string",
            "description": "Absolute AgentFS directory path.",
            "description_zh": "AgentFS 绝对目录路径。",
        },
    }

    output_type = "string"
    category = ToolCategory.FILE.value
    tool_sign = ToolSign.FILE_OPERATION.value

    def __init__(
        self,
        # See AgentFSReadFileTool for the runtime-injection rationale —
        # these three are filled by NexentAgent.create_local_tool from
        # AgentRunInfo.runtime_env, so they are exclude=True (hidden from
        # the agent editor UI and from ToolConfig.params persistence).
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
                "/workspaces/<user_id>/<workspace_name>/... paths only."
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
