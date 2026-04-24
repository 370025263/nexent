"""AgentFS write-file tool.

Writes (creates or overwrites) a UTF-8 text file inside the AgentFS sidecar,
scoped by the caller's workspace token. Mirrors AgentFSReadFileTool: the
``agentfs_url`` / ``agentfs_tenant`` / ``agentfs_token`` constructor args are
runtime-injected from ``AgentRunInfo.runtime_env`` by
``NexentAgent.create_local_tool`` and are excluded from the agent editor UI.

The tool POSTs to the sidecar's ``/write`` endpoint with JSON
``{"path": ..., "content": ...}``. Permission is enforced server-side via
the ACL §3.4 four-step discipline (whitelist -> public -> owner -> grant);
clients see only ALLOW / 404 / 403 outcomes here.
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx
from pydantic import Field
from smolagents.tools import Tool

from ..utils.observer import MessageObserver
from ..utils.tools_common_message import ToolCategory, ToolSign


logger = logging.getLogger("agentfs_write_file_tool")


class AgentFSWriteFileTool(Tool):
    """Create or overwrite a UTF-8 text file in the user's AgentFS workspace."""

    name = "agentfs_write_file"
    description = (
        "Create or overwrite a UTF-8 text file in AgentFS. The path must "
        "begin with the workspace path prefix from the system prompt's "
        "runtime context, OR with another user's workspace path that has "
        "been explicitly shared with the current user."
    )

    description_zh = (
        "在 AgentFS 中创建或覆写 UTF-8 文本文件。路径必须以 system prompt 运行上下文里给的"
        "工作区路径前缀开头，或者必须是被显式授权过的他人工作区路径。"
    )

    inputs = {
        "path": {
            "type": "string",
            "description": (
                "Absolute AgentFS file path. Must begin with /workspaces/. "
                "Cross-user writes require an existing grant from the owner."
            ),
            "description_zh": (
                "AgentFS 绝对文件路径，需以 /workspaces/ 开头；"
                "跨用户写入需要文件所有者已显式授权。"
            ),
        },
        "content": {
            "type": "string",
            "description": "UTF-8 text content to write.",
            "description_zh": "要写入的 UTF-8 文本内容。",
        },
    }
    output_type = "string"
    category = ToolCategory.FILE.value
    tool_sign = ToolSign.FILE_OPERATION.value

    # Cap accepted content size to keep one tool call sane.
    _MAX_BYTES = 1024 * 1024  # 1 MiB

    def __init__(
        self,
        # See AgentFSReadFileTool for the runtime-injection rationale; these
        # three are filled by NexentAgent.create_local_tool from
        # AgentRunInfo.runtime_env, hence exclude=True (hidden from the agent
        # editor UI and from ToolConfig.params persistence).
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
        self.running_prompt_zh = "正在写入 AgentFS 文件..."
        self.running_prompt_en = "Writing AgentFS file..."

    def _check_runtime(self) -> Optional[str]:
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

    def forward(self, path: str, content: str) -> str:
        err = self._check_runtime()
        if err:
            return err
        if not path.startswith("/workspaces/"):
            return (
                f"Refusing to write {path!r}: AgentFS write is scoped to "
                "/workspaces/<user_id>/<agent_id>/<name>/... paths only."
            )
        encoded = content.encode("utf-8")
        if len(encoded) > self._MAX_BYTES:
            return (
                f"Refusing to write {len(encoded)} bytes: agentfs_write_file "
                f"caps a single call at {self._MAX_BYTES} bytes."
            )
        headers = {
            "X-Tenant": self.agentfs_tenant,
            "X-Token": self.agentfs_token,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(
                    base_url=self.agentfs_url,
                    timeout=30,
                    headers=headers) as client:
                r = client.post("/write", json={"path": path, "content": content})
        except httpx.HTTPError as e:
            return f"AgentFS sidecar unreachable: {e}"
        if r.status_code == 404:
            return f"File or parent directory not found, or not accessible: {path}"
        if r.status_code == 403:
            return (
                f"Permission denied for {path}. If this is another user's "
                "workspace, ask them to grant write access first."
            )
        if r.status_code != 200:
            return f"AgentFS error {r.status_code}: {r.text[:200]}"
        return f"Wrote {len(encoded)} bytes to {path}"
