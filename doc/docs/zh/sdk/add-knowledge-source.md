# 接入知识源

> **2026-04-24 平台切换后的说明**
> Nexent 的知识库管控和检索都由 AgentFS 统一承载。本文档只讲 Nexent 侧如何接入 AgentFS；
> AgentFS 自身的多后端（本地 FS / Elasticsearch / DataMate）配置请看
> `agentfs.yml`（AgentFS 仓库 §2）。

## 1. 总览

```
前端 / API 客户端
     ↓ HTTPS (Nexent 鉴权)
Nexent backend
  /agentfs/kb  (CRUD)
  /agentfs/kb/search
  /agentfs/kb/{name}/files/upload
     ↓ HTTP (X-Tenant, X-Token)
AgentFS  (agentfs.yml 内配置各 backend)
  ├── local (ripgrep)
  ├── elasticsearch
  └── datamate
```

所有 KB 原语（创建、删除、上传、检索、状态、分块进度、审计）都走 AgentFS。Nexent 侧不再直连 ES / DataMate。

## 2. 新建 KB

```bash
curl -X POST http://nexent-backend:5010/agentfs/kb \
  -H "Authorization: Bearer <nexent_token>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "product-specs",
    "description": "产品规格文档",
    "backend": "local",
    "tags": ["specs"]
  }'
# 返回 201 + KB 元信息
```

参数：
- `name`：`[a-zA-Z0-9_-]{1,64}`
- `backend`：AgentFS `agentfs.yml.knowledge.backends[].id` 中的任一值；默认走 `default_backend`
- `processing`：可选，覆盖全局分块/摘要配置

## 3. 上传文件 → 自动分块

```bash
curl -X POST http://nexent-backend:5010/agentfs/kb/product-specs/files/upload \
  -H "Authorization: Bearer <nexent_token>" \
  -F "file=@./spec.pdf"
```

上传后 AgentFS 异步完成提取/分块/摘要/大纲。轮询进度：

```bash
curl http://nexent-backend:5010/agentfs/kb/product-specs/status
```

返回 `_status.yml` 的 JSON 化内容，参考 AgentFS 设计文档 §4.5。

## 4. 检索

```bash
curl -X POST http://nexent-backend:5010/agentfs/kb/search \
  -H "Authorization: Bearer <nexent_token>" \
  -H "Content-Type: application/json" \
  -d '{"kb_names": ["product-specs"], "query": "安全策略"}'
```

## 5. 删除

```bash
curl -X DELETE http://nexent-backend:5010/agentfs/kb/product-specs \
  -H "Authorization: Bearer <nexent_token>"
```

仅 KB 创建者（`dir.yml.created_by`）或持有 `X-Admin-Token` 的管理员可以删除。

## 6. 元信息文件

- `dir.yml`：KB 概览 + 可选分块覆盖（§4.4）。
- `.agent_file_meta/<file>/chunks.jsonl`：分块。
- `.agent_file_meta/<file>/summary.md`：摘要。
- `.agent_file_meta/<file>/outline.md`：大纲。
- `.agent_file_meta/_status.yml`：处理进度。

Agent 通过标准读文件工具（`agentfs_read_file_tool` / `AgentFSSearchKbTool`）访问这些文件，和访问普通知识库文件没有区别。

## 7. 迁移旧 `knowledge_record_t`

一次性脚本：

```bash
python scripts/migrate_kb_to_agentfs.py
```

详见 AgentFS 设计文档 §12。
