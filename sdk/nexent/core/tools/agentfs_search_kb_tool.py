"""AgentFS knowledge-base search tool.

Performs a BM25 search against all knowledge bases the tenant has, via the
AgentFS sidecar. URL/token come from runtime_env.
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


logger = logging.getLogger("agentfs_search_kb_tool")


class AgentFSSearchKbTool(Tool):
    """Search tenant knowledge bases via AgentFS."""

    name = "agentfs_search_kb"
    description = (
        "Search tenant knowledge bases through the AgentFS sidecar. Returns "
        "ranked snippets from the top matching documents. Pass kb_names=[] "
        "to search across every KB the tenant has."
    )

    description_zh = (
        "通过 AgentFS sidecar 在租户知识库中搜索。返回排序后的文档命中片段。"
        "传 kb_names=[] 可以在租户全部知识库中搜索。"
    )

    inputs = {
        "query": {
            "type": "string",
            "description": "Natural-language search query",
            "description_zh": "自然语言查询词",
        },
        "kb_names": {
            "type": "array",
            "description": "List of KB names to search; empty list searches all",
            "description_zh": "知识库名称列表；传空列表搜索全部",
            "default": [],
            "nullable": True,
        },
        "top_k": {
            "type": "integer",
            "description": "Maximum number of hits to return",
            "description_zh": "返回的最大命中数",
            "default": 5,
            "nullable": True,
        },
    }

    init_param_descriptions = {
        "agentfs_url": {
            "description": "AgentFS sidecar URL",
            "description_zh": "AgentFS sidecar URL",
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
    category = ToolCategory.SEARCH.value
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
        self.running_prompt_zh = "正在搜索知识库..."
        self.running_prompt_en = "Searching knowledge bases..."

    def _check_runtime(self) -> Optional[str]:
        if not (self.agentfs_url and self.agentfs_tenant and self.agentfs_token):
            return "AgentFS runtime is not configured for this agent."
        return None

    def forward(self, query: str, kb_names=None, top_k: int = 5) -> str:
        err = self._check_runtime()
        if err:
            return err
        body = {
            "kb_names": list(kb_names) if kb_names else [],
            "query": query,
            "top_k": max(1, int(top_k)),
        }
        headers = {
            "X-Tenant": self.agentfs_tenant,
            "X-Token": self.agentfs_token,
        }
        try:
            with httpx.Client(
                    base_url=self.agentfs_url,
                    timeout=30,
                    headers=headers) as client:
                r = client.post("/kb/search", json=body)
        except httpx.HTTPError as e:
            return f"AgentFS sidecar unreachable: {e}"
        if r.status_code != 200:
            return f"AgentFS error {r.status_code}: {r.text[:200]}"
        try:
            data = r.json()
        except json.JSONDecodeError:
            return f"AgentFS returned non-JSON response: {r.text[:200]}"
        hits = data.get("hits", [])
        if not hits:
            return f"No matches for query {query!r}"
        lines = [f"Top {len(hits)} hits for {query!r}:"]
        for i, h in enumerate(hits, 1):
            lines.append(
                f"  [{i}] kb={h.get('kb_name')} path={h.get('path')} "
                f"score={h.get('score'):.3f}"
            )
            snippet = h.get("snippet", "").strip()
            if snippet:
                lines.append(f"      {snippet}")
        return "\n".join(lines)
