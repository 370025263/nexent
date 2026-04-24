# 接入新知识库 Source 指南

## 三个层次及其关系

接入一个知识库 Source，涉及三个层次：**Core、Service、Tool**。先把它们的关系讲清楚，再讲怎么做。

```
┌──────────────────────────────────────────────────────────┐
│  管理平面（前端 UI → HTTP → App → Service）               │
│                                                          │
│  前端界面 ──> App 层 ──> Service 层 ──> Core ──> 向量库   │
│                                  └──> DB (knowledge_record_t) │
└──────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────┐
│  查询平面（Agent 运行时）                                   │
│                                                          │
│  Agent ──> Tool.forward(query) ──> Core ──> 向量库        │
└──────────────────────────────────────────────────────────┘
```

**Core** 是最底层，是对某个向量库系统的纯 SDK 封装，只负责和外部系统通讯（搜索、建索引、列 KB 等）。它**被 Service 和 Tool 共同使用**，但自己不包含任何业务逻辑。

**Service** 用 Core 实现 KB 的**管理操作**：创建知识库、同步 KB 列表、写文档索引、权限控制、进度追踪。Service 的调用方是 App 层（HTTP 接口），最终服务于前端管理界面。Agent 运行时**不经过 Service**。

**Tool** 是 Agent 的**运行时搜索接口**，继承自 `smolagents.Tool`。Agent 推理时调用 `Tool.forward(query)`，Tool 内部用 Core 执行搜索并返回结果。Tool 的调用方是 Agent，不经过 Service。

**`tool_configuration_service.py`** 是两个平面之间的胶水：它在测试/初始化 Tool 时，调用 Service 层的工厂方法（`get_vector_db_core()`、`get_embedding_model()` 等）来创建 Core 实例，再注入到 Tool 的构造函数里。

---

## 现有 Sources

### Elasticsearch（默认）

Nexent 自有向量库。文档经 data-process 服务分块、向量化后写入 ES。

- **Core**：`ElasticSearchCore`（`sdk/nexent/vector_database/elasticsearch_core.py`）
- **Service**：`ElasticSearchService`（`backend/services/vectordatabase_service.py`），负责创建/删除 KB、建索引、列举 KB 列表
- **Tool**：`KnowledgeBaseSearchTool`，构造时由 `tool_configuration_service` 注入 `vdb_core`（`ElasticSearchCore` 实例）和 `embedding_model`，`forward()` 调用 `vdb_core.hybrid_search()`

### DataMate

外部 DataMate 服务。KB 列表从 DataMate API 同步到本地 DB，搜索时直接调用 DataMate API。

- **Core**：`DataMateCore`（`sdk/nexent/vector_database/datamate_core.py`）
- **Service**：`datamate_service.py`，负责从 DataMate API 同步 KB 列表并写入 `knowledge_record_t`
- **Tool**：`DataMateSearchTool`，构造时**自己创建** `DataMateCore` 实例（不需要外部注入），`forward()` 直接调用 `DataMateCore.hybrid_search()`

### AgentFS

AgentFS sidecar 文件系统型知识库。

- **Service**：`agentfs_service.py`，封装对 AgentFS sidecar 的 HTTP 调用
- **Tool**：`AgentFSSearchKbTool`，调用 `agentfs_service.kb_search_as_user()`

---

## 接入步骤

### Step 1：实现 Core

Core 继承 `VectorDatabaseCore`（`sdk/nexent/vector_database/base.py`），实现对新向量库的底层调用。

```python
# sdk/nexent/vector_database/my_vectordb_core.py
from nexent.vector_database.base import VectorDatabaseCore

class MyVectorDBCore(VectorDatabaseCore):
    def __init__(self, base_url: str, api_key: str = ""):
        self.base_url = base_url
        self.api_key = api_key

    def hybrid_search(self, index_names, query_text, embedding_model=None,
                      top_k=5, weight_accurate=0.5, **kwargs):
        # 调用外部 API，把结果统一转换为
        # [{"document": {...}, "score": float, "index": str}, ...]
        response = _call_my_api(self.base_url, index_names, query_text, top_k)
        return [
            {"document": hit["fields"], "score": hit["score"], "index": hit["index_name"]}
            for hit in response["hits"]
        ]

    def get_user_indices(self, index_pattern="*"):
        # 返回可用的 KB ID 列表
        return _call_my_api_list(self.base_url)

    # VectorDatabaseCore 还有其他抽象方法，管理平面不用则 raise NotImplementedError
    def create_index(self, index_name, embedding_dim=None): raise NotImplementedError
    def delete_index(self, index_name): raise NotImplementedError
    ...
```

> 如果你的 Source 不需要在 Nexent 里管理索引生命周期（只读），未用到的抽象方法直接 `raise NotImplementedError` 即可。

### Step 2：实现 Tool

Tool 直接使用 Core 执行搜索，是 Agent 调用的入口。参考 `DataMateSearchTool` 的模式——Core 在 Tool 内部自行创建，不需要外部注入。

```python
# sdk/nexent/core/tools/my_vectordb_search_tool.py
import json
import logging
from pydantic import Field
from smolagents.tools import Tool
from ...vector_database.my_vectordb_core import MyVectorDBCore
from ..utils.tools_common_message import SearchResultTextMessage, ToolCategory, ToolSign

logger = logging.getLogger("my_vectordb_search_tool")


class MyVectorDBSearchTool(Tool):
    name = "my_vectordb_search"
    description = (
        "Searches MyVectorDB knowledge base and returns the most relevant results. "
        "Use this tool for questions about knowledge indexed in MyVectorDB."
    )
    description_zh = "在 MyVectorDB 知识库中检索相关内容。"

    inputs = {
        "query": {
            "type": "string",
            "description": "The search query.",
            "description_zh": "搜索查询词",
        }
    }
    output_type = "string"
    category = ToolCategory.SEARCH.value
    tool_sign = ToolSign.KNOWLEDGE_BASE.value

    init_param_descriptions = {
        "server_url": {"description": "MyVectorDB server URL", "description_zh": "服务器地址"},
        "index_names": {"description": "KB IDs to search", "description_zh": "要搜索的知识库 ID 列表"},
        "top_k": {"description": "Max results to return", "description_zh": "最大返回数量"},
    }

    def __init__(
        self,
        server_url: str = Field(description="MyVectorDB server URL"),
        index_names: list = Field(description="KB IDs to search"),
        top_k: int = Field(description="Max results to return", default=3),
        observer=Field(default=None, exclude=True),
    ):
        super().__init__()
        # Core 在 Tool 内部创建
        self.core = MyVectorDBCore(base_url=server_url)
        self.index_names = index_names or []
        self.top_k = top_k
        self.observer = observer
        self.record_ops = 1

    def forward(self, query: str) -> str:
        if not self.index_names:
            return json.dumps("No knowledge base selected.", ensure_ascii=False)

        raw_results = self.core.hybrid_search(
            index_names=self.index_names,
            query_text=query,
            top_k=self.top_k,
        )

        results = []
        for i, item in enumerate(raw_results):
            doc = item["document"]
            msg = SearchResultTextMessage(
                title=doc.get("title", ""),
                text=doc.get("content", ""),
                source_type="my-vector-db",
                url=doc.get("path_or_url", ""),
                filename=doc.get("filename", ""),
                published_date=doc.get("create_time", ""),
                score=item.get("score", 0),
                cite_index=self.record_ops + i,
                search_type=self.name,
                tool_sign=self.tool_sign,
            )
            results.append(msg.to_model_dict())

        self.record_ops += len(results)
        return json.dumps(results, ensure_ascii=False)
```

**Tool 的 `forward()` 返回格式必须和其他 Tool 一致**（`SearchResultTextMessage.to_model_dict()`），因为 Agent 会统一消费这个格式。

### Step 3：注册到 `__init__.py`

```python
# sdk/nexent/core/tools/__init__.py

from .my_vectordb_search_tool import MyVectorDBSearchTool   # 新增

__all__ = [
    ...,
    "MyVectorDBSearchTool",   # 新增
]
```

完成后 Agent 即可使用：

```python
from nexent.core.tools import MyVectorDBSearchTool

tool = MyVectorDBSearchTool(
    server_url="http://my-vectordb:9200",
    index_names=["kb-prod-001"],
    top_k=5,
)
```

---

## 可选：让管理界面能列出和同步该 Source 的 KB

上面三步完成后 Agent 已经可以搜索。如果还需要在前端 UI 里展示、同步这个 Source 的 KB 列表，则继续以下步骤。这部分逻辑与 Agent 查询完全独立。

### Step 4：实现 Service

Service 负责把外部系统的 KB 列表同步到本地 `knowledge_record_t` 表，并处理增删同步。参考 `datamate_service.py`：

```python
# backend/services/my_vectordb_service.py
import logging
from typing import Dict, Any
from consts.const import MY_VECTORDB_URL           # 在 const.py 里定义
from database.knowledge_db import upsert_knowledge_record, delete_knowledge_record
from nexent.vector_database.my_vectordb_core import MyVectorDBCore

logger = logging.getLogger("my_vectordb_service")


async def sync_knowledge_bases(tenant_id: str, user_id: str) -> Dict[str, Any]:
    """Fetch KB list from MyVectorDB and sync to local knowledge_record_t."""
    core = MyVectorDBCore(base_url=MY_VECTORDB_URL)
    kb_ids = core.get_user_indices()

    for kb_id in kb_ids:
        upsert_knowledge_record({
            "index_name": kb_id,
            "knowledge_name": kb_id,          # 或从 API 取名称
            "knowledge_sources": "my-vector-db",  # ← 标识 Source 类型
            "tenant_id": tenant_id,
            "user_id": user_id,
        })

    return {"synced": len(kb_ids)}
```

`knowledge_sources` 字段（`knowledge_record_t.knowledge_sources`）是区分不同 Source 的标识，写入后前端可以按此字段过滤。

### Step 5：在 `list_indices` 里排除新 Source

`vectordatabase_service.py` 的 `list_indices` 方法只处理 ES 类型的 KB（需要去 ES 里查 index 是否存在）。新 Source 的 KB 没有 ES index，需要跳过，否则会因找不到 ES index 而被过滤掉：

```python
# backend/services/vectordatabase_service.py  list_indices 方法内，约第 674 行
if record['knowledge_sources'] in ('datamate', 'my-vector-db'):
    continue
```

### Step 6：实现 App 层（HTTP 接口）

```python
# backend/apps/my_vectordb_app.py
from http import HTTPStatus
from fastapi import APIRouter, Header
from starlette.responses import JSONResponse
from services import my_vectordb_service
from utils.auth_utils import get_current_user_id

router = APIRouter(prefix="/my-vectordb")

@router.post("/sync")
async def sync_kbs(authorization: str = Header(None)):
    user_id, tenant_id, _ = get_current_user_id(authorization)
    result = await my_vectordb_service.sync_knowledge_bases(tenant_id, user_id)
    return JSONResponse(status_code=HTTPStatus.OK, content=result)
```

然后在 `backend/apps/app_factory.py` 里注册：

```python
from apps.my_vectordb_app import router as my_vectordb_router
app.include_router(my_vectordb_router)
```

---

## 速查：每个文件的职责

| 文件 | 职责 | 是否必须 |
|---|---|---|
| `sdk/.../vector_database/my_vectordb_core.py` | 底层 SDK，封装对外部系统的网络调用 | 是（或内联到 Tool） |
| `sdk/.../core/tools/my_vectordb_search_tool.py` | Agent 搜索入口，调用 Core 并格式化结果 | **是** |
| `sdk/.../core/tools/__init__.py` | 导出注册，让 Agent 能 import 到 Tool | **是** |
| `backend/services/my_vectordb_service.py` | KB 列表同步业务逻辑，调用 Core + 写 DB | 可选（管理 UI） |
| `backend/apps/my_vectordb_app.py` | HTTP 接口，调用 Service | 可选（管理 UI） |
| `backend/services/vectordatabase_service.py` | 在 `list_indices` 里过滤新 Source | 可选（管理 UI） |
