"""AgentFS knowledge-base search tool.

Performs a BM25 search against all knowledge bases the tenant has, via the
AgentFS sidecar. URL/token come from runtime_env.
"""
from __future__ import annotations

import json
import logging
import time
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

    output_type = "string"
    category = ToolCategory.SEARCH.value
    tool_sign = ToolSign.FILE_OPERATION.value

    def __init__(
        self,
        # See AgentFSReadFileTool for runtime-injection rationale.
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
        headers = {
            "X-Tenant": self.agentfs_tenant,
            "X-Token": self.agentfs_token,
        }
        kb_names_list = list(kb_names) if kb_names else []
        try:
            with httpx.Client(
                    base_url=self.agentfs_url,
                    timeout=30,
                    headers=headers) as client:
                # Step 1: allocate a session id by reading .search/control.
                r = client.get("/read", params={"path": ".search/control"})
                if r.status_code != 200:
                    return f"AgentFS error {r.status_code}: {r.text[:200]}"
                sid = (r.json().get("content") or "").strip()
                if not sid:
                    return "AgentFS returned an empty .search session id"

                # Step 2: write the query (and optional kb_names scope) to the
                # session's query field. Hook dispatches the actual search in
                # a background thread.
                r = client.post(
                    "/write",
                    json={
                        "path": f".search/{sid}/query",
                        "content": query,
                        "kb_names": kb_names_list,
                    },
                )
                if r.status_code != 200:
                    return (f"AgentFS write error {r.status_code}: "
                            f"{r.text[:200]}")

                # Step 3: poll .status until "done" or "error".
                # 30s ceiling at 200ms cadence = 150 iterations.
                status = "running"
                for _ in range(150):
                    r = client.get(
                        "/read",
                        params={"path": f".search/{sid}/.status"},
                    )
                    if r.status_code != 200:
                        return (f"AgentFS status read error {r.status_code}: "
                                f"{r.text[:200]}")
                    status = (r.json().get("content") or "").strip()
                    if status in ("done", "error"):
                        break
                    time.sleep(0.2)
                if status != "done":
                    if status == "error":
                        # Surface the error message in the result body.
                        r = client.get(
                            "/read",
                            params={"path": f".search/{sid}/result"},
                        )
                        body = (r.json().get("content") if r.status_code == 200
                                else r.text)
                        return f"AgentFS search failed: {body}"
                    return (f"AgentFS search timed out (status={status!r}) "
                            f"for query {query!r}")

                # Step 4: read the result. Hook returns TSV
                # "kb_name/path<TAB>score<TAB>snippet" lines.
                r = client.get(
                    "/read",
                    params={"path": f".search/{sid}/result"},
                )
                if r.status_code != 200:
                    return (f"AgentFS result read error {r.status_code}: "
                            f"{r.text[:200]}")
                tsv = (r.json().get("content") or "").rstrip("\n")

                # Best-effort cleanup; failure here should not affect output.
                try:
                    client.request(
                        "DELETE", "/delete",
                        params={"path": f".search/{sid}"},
                    )
                except httpx.HTTPError:
                    pass
        except httpx.HTTPError as e:
            return f"AgentFS sidecar unreachable: {e}"

        if not tsv:
            return f"No matches for query {query!r}"
        lines = tsv.split("\n")
        # Truncate to the requested top_k since the hook hard-codes top_k=5.
        cap = max(1, int(top_k))
        out = [f"Top {min(len(lines), cap)} hits for {query!r}:"]
        for i, line in enumerate(lines[:cap], 1):
            parts = line.split("\t", 2)
            if len(parts) == 3:
                kb_path, score, snippet = parts
                out.append(f"  [{i}] {kb_path}  score={score}")
                if snippet.strip():
                    out.append(f"      {snippet.strip()}")
            else:
                out.append(f"  [{i}] {line}")
        return "\n".join(out)
