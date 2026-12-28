# AI Agent App — 航空客服知识库 Agent

一个可运行的全栈 AI Agent 应用：用户在网页上传航司文档，系统自动切分、向量化入库；对话时模型自主决定是否检索知识库，答案附带可追溯的引用编号。

技术栈刻意选用与岗位 JD 对齐的组合：FastAPI + LangGraph + PostgreSQL/pgvector + Next.js。

---

## 一、能力清单

| 能力 | 状态 | 说明 |
|---|---|---|
| 文档上传 → 解析 → 切块 → 向量化 | 已验证 | `text/plain` 等白名单类型，`BAAI/bge-m3` 1024 维 |
| 语义检索（pgvector HNSW 余弦） | 已验证 | `document_chunks.embedding` + `document_chunks_embedding_hnsw` |
| 按用户隔离检索 | 已验证 | 检索 SQL 强制 `JOIN chat_files WHERE cf.user_id = :user_id` |
| 失败关闭（无用户上下文则不检索） | 已验证 | contextvar 取不到 `user_id` 时直接拒绝，不退化成全库查询 |
| 模型自主决定是否检索 | 已验证 | 事实类问题触发、常识类问题不触发 |
| 答案带 `[1]` 引用编号 | 已验证 | 提示词强制，且不改写原文时间/数值语义 |
| 文件列表（含分块数） | 已验证 | `GET /api/v1/files` + 前端 `/rag` 页面 |
| 文件删除（级联清理分块） | 已验证 | `ON DELETE CASCADE`，库行与磁盘字节都清 |
| 会话级隔离的 Agent 记忆 | 已验证 | 每会话独立 `thread_id`，不再共用 checkpoint |

## 二、架构与请求链路

