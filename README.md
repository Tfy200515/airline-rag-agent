# AI Agent App — 航空客服知识库 Agent

一个可运行的全栈 AI Agent 应用：用户在网页上传航司文档，系统自动切分、向量化入库；对话时模型自主决定是否检索知识库，答案附带可追溯的引用编号。

技术栈刻意选用与岗位 JD 对齐的组合：FastAPI + LangGraph + PostgreSQL/pgvector + Next.js。

---

## 一、能力清单

| 能力 | 状态 | 说明 |
|---|---|---|
| 文档上传 → 解析 → 切块 → 向量化 | ✅ 已验证 | `text/plain` 等白名单类型，`BAAI/bge-m3` 1024 维 |
| 语义检索（pgvector HNSW 余弦） | ✅ 已验证 | `document_chunks.embedding` + `document_chunks_embedding_hnsw` |
| 按用户隔离检索 | ✅ 已验证 | 检索 SQL 强制 `JOIN chat_files WHERE cf.user_id = :user_id` |
| 失败关闭（无用户上下文则不检索） | ✅ 已验证 | contextvar 取不到 `user_id` 时直接拒绝，不退化成全库查询 |
| 模型自主决定是否检索 | ✅ 已验证 | 事实类问题触发、常识类问题不触发 |
| 答案带 `[1]` 引用编号 | ✅ 已验证 | 提示词强制，且不改写原文时间/数值语义 |
| 文件列表（含分块数） | ✅ 已验证 | `GET /api/v1/files` + 前端 `/rag` 页面 |
| 文件删除（级联清理分块） | ✅ 已验证 | `ON DELETE CASCADE`，库行与磁盘字节都清 |
| 会话级隔离的 Agent 记忆 | ✅ 已验证 | 每会话独立 `thread_id`，不再共用 checkpoint |

## 二、架构与请求链路

```
浏览器 (localhost:3000)
  │
  ├── React 页面：(dashboard)/rag  ── 知识库管理
  │                 (dashboard)/chat ── 对话（WebSocket 流式）
  │
  ├── Next.js Route Handler（代理层，端口 3000）
  │     /api/files/*        → 透传 Authorization / cookie 到后端
  │     /api/auth/*         → 登录、刷新、写入 httpOnly cookie
  │
  └── FastAPI (localhost:8000, 前缀 /api/v1)
        ├── routes/v1/files.py       上传 / 列表 / 下载 / 删除
        ├── services/file_upload.py  切块 + 调 embedding + 入库
        ├── services/agent_session.py WebSocket 会话编排
        └── agents/langgraph_assistant.py
              ├── 提示词：航空客服（prompts.py）
              ├── 工具：search_documents / current_datetime
              └── LangGraph 图：agent ⇄ tools 条件边
                    │
                    └── repositories/document_chunk.py
                          search_similar(query_embedding, user_id, top_k)
                              ↓
                        PostgreSQL 16 + pgvector
                          chat_files / document_chunks / tool_calls
```

一次问答的完整路径：

1. 前端通过 `Sec-WebSocket-Protocol: access_token.<JWT>` 建立 WS 连接
2. `agent_session` 写入用户 turn，设 contextvar `current_user_id`、`thread_id=conversation_id`
3. LangGraph `agent` 节点把工具绑定后调用模型（SiliconFlow `Qwen/Qwen3.5-4B`，温度 0.2）
4. 若模型发起工具调用 → `tools` 节点执行 `search_documents`
5. `search_documents` 读 contextvar 里的 `user_id` → 生成 query 向量 → 带用户过滤的向量检索
6. 片段回填进消息 → 模型生成带 `[1]` 编号的答案 → 流式推回前端
7. `tool_calls` 表落一条记录（工具名、参数、耗时、状态）

## 三、版本演进（git tag）

| Tag | 内容 |
|---|---|
| `rag-v1` | RAG 闭环跑通：上传、切块、向量化、检索工具注册、对话引用 |
| `rag-v2` | 用户级检索隔离 + 会话级 thread_id 隔离 + 航空客服专用提示词 + 换用 4B 模型 |
| `rag-v3` | 文件列表/删除接口 + 前端知识库页面 `/rag` + 分块数统计 |
| `rag-v4` | 强制 `[1]` 引用编号 + 禁止改写原文时间/数值语义 |

## 四、关键设计决策（面试重点）

**1. 检索隔离放在 SQL 层，不靠应用层过滤**

```sql
SELECT ... FROM document_chunks dc
JOIN chat_files cf ON cf.id = dc.file_id
WHERE cf.user_id = CAST(:user_id AS uuid)
ORDER BY dc.embedding <=> CAST(:query_embedding AS vector)
LIMIT :top_k
```

用 `JOIN` 而非 `LEFT JOIN`，保证没有归属文件的 chunk 不可能被返回。

**2. 失败关闭（fail-closed）而非失败开放**

`search_documents` 从 contextvar 取不到 `user_id` 时直接返回"拒绝检索"，绝不退化成"查全库"。宁可答不出来，不能越权。

**3. 会话记忆必须绑定 thread_id**

LangGraph 编译时挂 `MemorySaver`，若 `thread_id` 用默认值 `"default"`，所有用户所有会话会共享同一 checkpoint —— 别人的对话会被拼进你的上下文。修复方式是 `thread_id=self.current_conversation_id or "default"`。

**4. 提示词要成段替换，不能拼接**

脚手架默认提示词写着 "You are a general-purpose assistant, not a document-lookup bot"，与 RAG 场景直接冲突，导致模型跳过检索直接说"无法访问实时信息"。改为独立的航空客服提示词（不拼接默认提示词），并明确"禁止在检索前说无法获取"。

**5. 上下文注入用 contextvar，不用函数参数透传**

工具函数的签名由 LLM 工具协议决定，没法塞 `user_id`；用 `contextvars` 在请求入口 set、出口 reset，工具内部按需读取。

## 五、数据模型

| 表 | 关键字段 | 说明 |
|---|---|---|
| `users` | `id`、`email`、`hashed_password` | 认证主体 |
| `chat_files` | `id`、`user_id`→users、`filename`、`size`、`mime_type`、`file_type`、`storage_path`、`parsed_content` | 一次上传一行，`user_id` 建索引 |
| `document_chunks` | `id`、`file_id`→chat_files(CASCADE)、`chunk_index`、`content`、`embedding vector(1024)` | HNSW 余弦索引 |
| `tool_calls` | `id`、`message_id`、`tool_name`、`args`、`result`、`status`、`started_at`、`duration_ms` | Agent 工具调用审计 |

## 六、快速开始

前置：Docker、Docker Compose、一个 SiliconFlow API Key。

```bash
# 1. 配置
cp backend/.env.example backend/.env
# 编辑 backend/.env，填入 OPENAI_API_KEY（SiliconFlow 的 key）

# 2. 起后端栈（app / db / redis / celery 系列）
cd ~/ai_agent_app && make dev

# 3. 跑迁移
docker compose -f docker-compose.dev.yml exec app alembic upgrade head

# 4. 起前端（构建型镜像，改代码后必须 --build）
docker compose -f docker-compose.frontend.yml up -d --build
```

访问：

- 前端 `http://localhost:3000`
- API 文档 `http://localhost:8000/docs`

默认测试账号需自行注册或由种子脚本创建。

## 七、验收清单（均已实测通过）

| # | 操作 | 期望 |
|---|---|---|
| 1 | `GET /api/v1/files` | 返回当前用户文件，含 `chunk_count` |
| 2 | 打开 `/rag` | 列表显示文件名、大小、类型、分块数（0 为琥珀色） |
| 3 | 上传文档 | `POST /api/v1/files/upload` → `201`，列表新增一行 |
| 4 | 删除文档 | `DELETE /api/v1/files/{id}` → `204`，行消失 |
| 5 | 删除后查库 | `chat_files` 与 `document_chunks` 均无残留（级联） |
| 6 | 问「MU5121 的登机口」 | 触发 `search_documents`，答 `B12[1]` |
| 7 | 问「托运行李超重怎么收费」 | 答 `20 公斤`、`1.5%[1]`，不改写为"建议提前到达" |
| 8 | 问「登机口是什么意思」 | **不触发检索**，直答并标注"通用航空知识" |
| 9 | 无文档账号问同一航班 | 答"文档中不包含"，不泄露他人数据 |
| 10 | 一条问题含两个事实 | 同一轮内并行发起多条检索 |

## 八、已知限制

- **没有真实航班数据源**：登机口、航班状态等信息只能来自用户上传的文档，不能查询实时航班动态。要接实时数据需引入航司/机场 API 或第三方数据服务。
- **引用编号不可点击**：目前 `[1]` 是纯文本，未做前端跳转到原文片段的锚点。
- **未做切块策略调优**：当前按固定长度切分，长文档的段落完整性未优化（如按标题/语义边界切）。
- **未做检索质量评测集**：缺少 recall@k、答案忠实度等离线指标。
- **无多知识库概念**：`knowledge_bases` 相关迁移为空壳，当前按"我的全部文档"单一集合检索。

## 九、后续计划

1. 引入评测集：为固定问答对计算 recall@k 与引用准确率，作为回归测试
2. 切块优化：按语义/标题边界切分，重叠窗口
3. 引用可追溯：前端点 `[1]` 弹出对应原文片段
4. 多文档类型：PDF / DOCX 解析接入（已有白名单，未验证解析质量）
5. 工具扩展：在具备真实数据源的前提下再接入航班状态查询
