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
| 知识库导航入口 | ✅ 已验证 | Header 与 Sidebar 均可进入 `/rag`，无需手输地址 |
| 仪表盘真实指标 | ✅ 已验证 | 向量数、文档数由 `listFiles()` 聚合 `chunk_count`，非硬编码 |
| 检索评测（recall@k） | ✅ 已验证 | 40 条标注题：recall@1 = 93.75%、recall@3 = 100% |
| 跨文档多跳评测 | ✅ 已验证 | 5 条复合题，两篇文档同时进 top-5 的比例 = 100% |
| 答案级评测 | ✅ 已验证 | 20 条人工标准答案，关键事实命中 100%、引用率 89%、负样本声明正确 |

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
| `rag-v5` | 检索评测套件：12 篇语料 + 35 条题库，recall@3 = 1.0 |
| `rag-v6` | 跨文档多跳评测：5 条复合题，全命中率 100%（top_k = 5 的必要性由对照实验验证） |
| `rag-v7` | 答案级评测：20 条人工标准答案，关键事实命中 100%，暴露引用执行不稳定（0.89） |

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

**6. top_k = 5 是评测出来的，不是拍的**

多跳题里 Q36、Q37 的第二个文档都排在第 4 位。把 `top_k` 从 5 降到 3 做对照实验，多跳全命中率从 100% 掉到 60%，而且 `airline.txt` 这种无关文档会挤进前三。所以 `search_documents` 固定 `top_k=5`：刚好够用，不是越多越好，因为每多一条都会挤占模型的上下文预算。

**7. 评测只测检索层，不测对话**

把「检索」和「生成」拆开评：检索错了，再好的模型也答不对；检索对了，答案错才是模型问题。分开测才能定位问题所在。所以评测脚本直接调 embedding 接口 + 复用生产环境同一段 SQL，不经 LangGraph，几秒跑完、可复现。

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
| 11 | 从 Header / Sidebar 点「知识库」 | 直接进入 `/rag`，无需手输 URL |
| 12 | 打开仪表盘 | 卡片显示实际向量数与文档数，与 `count(*)` 一致 |
| 13 | 跑 `evaluate_retrieval.py` | recall@1 = 0.9375、recall@3 = 1.0、负样本 3/3 |
| 14 | 跑多跳题 Q36-Q40 | `multi_hop_all_hit = 1.0`，两篇文档均进 top-5 |
| 15 | 跑 `evaluate_answers.py` | 20 条关键事实全中、负样本声明"文档中不包含" |

## 八、已知限制

- **没有真实航班数据源**：登机口、航班状态等信息只能来自用户上传的文档，不能查询实时航班动态。要接实时数据需引入航司/机场 API 或第三方数据服务。
- **引用编号不可点击**：目前 `[1]` 是纯文本，未做前端跳转到原文片段的锚点。
- **未做切块策略调优**：当前按固定长度切分，长文档的段落完整性未优化（如按标题/语义边界切）。
- **引用执行不稳定**：19 条触发了检索的回答里有 2 条未携带 `[1]` 编号（内容正确但无出处），引用率 0.89；且漏标位置在两次运行间漂移（Q13/Q18 → Q8/Q14），说明提示词约束不可靠，需代码级校验。
- **文档外问题存在幻觉风险**：问"股票代码"时模型给出编造的 "MU" 并自称"通用航空知识"，语气自信且带免责声明。当前仅靠提示词约束"文档不包含就直说"，无代码级兜底。
- **无多知识库概念**：`knowledge_bases` 相关迁移为空壳，当前按"我的全部文档"单一集合检索。
- **单机部署**：Docker 装在 WSL 内，关掉终端后 WSL 虚拟机关机会带走全部容器；生产环境需改为 `restart: unless-stopped` + systemd 或 Docker Desktop。

## 九、后续计划

1. 引用代码级校验：输出后检查每个含数字/事实的句子是否带编号，缺失则补标或重试（提示词加固已试过，无效）
2. 幻觉抑制：收紧"可给行业通用规则"的许可范围，或在回答前加一道"文档未覆盖则拒答"的判定
3. 查询分解：复合问题把子查询拆开分别检索再合并，验证能否在 top_k = 3 下保住多跳全命中
3. 切块优化：按语义/标题边界切分，重叠窗口
4. 引用可追溯：前端点 `[1]` 弹出对应原文片段
5. 多文档类型：PDF / DOCX 解析接入（已有白名单，未验证解析质量）
6. 工具扩展：在具备真实数据源的前提下再接入航班状态查询

## 十、检索评测（Retrieval Evaluation）

知识库能不能答对问题，取决于检索这一层有没有把正确文档捞出来。为此建了一套可复现的离线评测：不经过对话模型，只测「检索」这一环，几秒钟跑完、结果可复现。

### 评测集

- **语料**：12 篇航空客服知识文档（航班信息、行李额度、超重计费、改签退票、休息室、特殊服务、值机规则、随身物品限制、延误赔偿、宠物运输、婴儿儿童、常旅客里程），与原有 `airline.txt` 共 13 篇、13 个分块。
- **题库**：40 条 —— 32 条单文档题（每题标注唯一正确文档）+ 5 条跨文档多跳题（需两篇文档同时命中）+ 3 条负样本（文档中不存在答案，用于验证检索不会硬塞不相关文档）。

### 结果（admin 账号，13 分块，bge-m3，top-k = 5）

| 指标 | 数值 | 换算 |
| --- | --- | --- |
| 单文档题数 | 32 | — |
| recall@1 | 0.9375 | 30 / 32 |
| recall@3 | 1.0000 | 32 / 32 |
| recall@5 | 1.0000 | 32 / 32 |
| MRR | 0.9688 | — |
| 多跳题数 | 5 | — |
| 多跳全命中率 | 1.0000 | 5 / 5 |
| 负样本通过率 | 1.0000 | 3 / 3 |

**结论：32 条单文档题没有一条落到 top-3 之外；5 条多跳题的两篇必需文档全部进了 top-5。** 两条非 top-1 命中均为语料表述交叉所致，不是检索失效。

### 两条 rank = 2 的原因（如实记录）

| 问题 | 期望文档 | 实际 top-1 | 原因 |
| --- | --- | --- | --- |
| MU5121 的登机口是哪个 | `flight_mu5121.txt` | `lounge_access.txt` | 休息室文档含「B12 登机口对面」，字面重合 |
| 单件托运行李最重能到多少公斤 | `baggage_overweight.txt` | `baggage_allowance.txt` | 额度文档中「公斤」密度更高 |

两者在 top-3 内均能取回正确答案，实际对话仍能正确作答（登机口 B12 已实测确认）。

### 跨文档多跳题（Q36-Q40）

5 条复合题，每条需要两篇不同主题的文档才能答全：

| # | 问题 | 需要同时命中的文档 | 实测排名 |
| --- | --- | --- | --- |
| 36 | MU5121 经济舱 25 公斤行李，登机口在哪、超重收多少 | `flight_mu5121` + `baggage_overweight` | 4 + 2 |
| 37 | 金卡会员 32 公斤行李，超重费多少、能否进休息室 | `baggage_overweight` + `lounge_access` | 1 + 4 |
| 38 | 机械故障延误 8 小时，赔多少、能否去休息室 | `delay_compensation` + `lounge_access` | 1 + 3 |
| 39 | 带 2 岁宝宝，婴儿票多少钱、婴儿车能否免费托运 | `infant_child` + `baggage_allowance` | 1 + 2 |
| 40 | 改签到明天，同时托运宠物，改签费与宠物运费各多少 | `change_refund` + `pet_transport` | 2 + 1 |

5 条全部命中（`multi_hop_all_hit = 1.0`）。注意 Q36、Q37 的第二个文档都排在第 4 位 —— 这条信息直接引出了下面的对照实验。

### top_k 对照实验（5 vs 3）

只改 `questions.json` 的 `top_k` 一个数字，其余不动：

| top_k | recall@3 | recall@5 | 多跳全命中 | 现象 |
| --- | --- | --- | --- | --- |
| 5（生产值） | 1.0 | 1.0 | **1.0** | 两篇必需文档都在前五 |
| 3 | 1.0 | — | **0.6** | Q36、Q37 的第二篇文档落在第 4 位被截断，`airline.txt` 挤进前三 |

结论：单文档题对 top_k 不敏感（3 就够了），但复合问题需要 top_k = 5 才有余量。生产代码 `search_documents` 固定 `top_k=5` 由此有了数据依据，而非经验取值。

### 负样本的诚实说明

向量检索永远返回 top-k，因此「文档里没有」的问题也会带回一个最相似的块。3 条负样本的 top-1 余弦距离分别为 0.5756 / 0.4710 / 0.6469，均高于阈值 0.45，判定通过；其中「上海到北京高铁几小时」仅高出阈值 0.02，属勉强通过。

真正的防线是提示词里「文档中不包含就直说」的约束，该行为已用无文档账号（tester）实测：问 MU5121 得到"文档中不包含"，未产生虚构内容。

### 复现方式

```bash
# 上传语料（幂等性有限，重复执行会产生同名记录，需先在 /rag 页面删除旧记录）
docker compose -f docker-compose.dev.yml exec app python /app/app/eval_kit/upload_corpus.py

# 跑评测：结果打印到终端，明细写入 /tmp/eval_results.json
docker compose -f docker-compose.dev.yml exec app python /app/app/eval_kit/evaluate_retrieval.py

# 取回明细（backend/app 是只读挂载，必须在宿主机侧重定向）
docker compose -f docker-compose.dev.yml exec app cat /tmp/eval_results.json \
  > backend/app/eval_kit/eval_results.json
```

### 已知局限

- 每个文档只有 1 个分块（文档本身很短），检索粒度等于文档粒度，未验证更细分块对召回的影响。
- 多跳题只有 5 条，且都是「两文档两事实」，未覆盖需要三篇以上文档或存在推理链的复合问题。
- 只评测检索层，未评测基于检索结果的答案正确率（answer-level 指标需另建人工标注集）。
- 业务问答由单一用户（admin）评测，未覆盖多租户隔离下的召回表现（隔离性由 tester 账号反向验证，见验收清单）。

## 十一、答案级评测（Answer Evaluation）

检索层测的是"材料有没有捞出来"，答案层测的是"捞出来之后有没有照着答对"。这一层要真调模型，所以慢、花钱，也不能只看一次，得靠可复现的判定规则。

### 方法：关键事实匹配，不用 LLM 打分

20 条人工标注题，每条写两个东西：

- `must_contain`：回答里必须出现的关键事实（如 `1.5%`、`B12`、`36周`）
- `must_not_contain`：出现即判错的错误事实（如 `1.5‰`、`B21`、`32周以上不予承运`）

比较时忽略空白与全半角差异，让「20 公斤」与「20公斤」等价。全部是字符串匹配，不用 LLM 当裁判 —— 这样同一批回答重判结果恒定。

### 结果（第一次运行，即 rag-v7 基线）

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| 题数 | 20 | 覆盖航班/行李/改签/休息室/特殊服务/值机/随身限制/延误/宠物/婴儿/里程 |
| 关键事实命中率 | **1.0000** | 20 / 20，含无错误事实 |
| 引用率（全部） | 0.8500 | 17 / 20 带 `[1]` 编号 |
| **引用率（检索后）** | **0.8947** | 17 / 19，分母排除"按需不检索"的题 |
| 检索触发率 | 0.9500 | 19 / 20，唯一漏检是"充电宝能否托运"（模型判为通用常识） |
| 平均引用数 | 3.5 处 / 条 | — |
| 负样本声明 | ✅ 通过 | 问"股票代码"答"不属于上传文档中的内容" |

### 首轮 0.9 分的两个 FAIL 是判分器的错，不是模型的错

第一版判定规则把两条正确答案判成失败，如实记录在这里：

| 题 | 被判错的原因 | 真相 |
| --- | --- | --- |
| 单件行李最重多少公斤 | 规则把 `30公斤` 设为禁词 | 回答开头正确写出"不超过 32 公斤[1]"，后面合法引用公务舱 30 公斤额度 |
| 机械故障延误赔多少 | 规则把 `不承担赔偿` 设为禁词 | 回答正确写出"补偿 200 元[1]"，同时引用文档原文"非航司原因不承担赔偿" |
| 负样本（股票代码） | 规则要求出现"不包含" | 模型答"这不属于上传文档中的内容"，语义正确、措辞不同 |

修正规则后用 `--rejudge` 模式重判（**不重新调模型**），准确率从 0.90 变为 1.00。这个设计保证了"指标变化来自规则修正，而不是模型这次答得更好"。

### 真实问题一：引用执行不稳定（和不成功的提示词实验）

第一次跑，19 条触发了检索的回答里有 2 条（孕妇乘机、宠物进客舱）**内容完全正确但没有 `[1]` 编号**。宠物那条几乎逐字引用了文档："仅限导盲犬、助听犬等工作犬可进客舱，需提前 48 小时申请"，却没有标出处。

于是做了一次提示词加固实验：在 `prompts.py` 的 `# Citations` 段末加一句输出前自查（"每个陈述句若无编号，要么补编号，要么改写成文档未覆盖"）。重跑结果：

| 指标 | 加固前 | 加固后 | 结论 |
| --- | --- | --- | --- |
| 关键事实命中率 | 1.0000 | 0.9500 | 掉（其中一条是判定陷阱，修掉后回 1.0） |
| 引用率（检索后） | 0.8947 | 0.8947 | **完全没变** |
| 漏标题目 | Q13、Q18 | Q8、Q14 | **位置变了，数量没变** |
| 负样本 | ✅ 正确拒绝 | ❌ 编造 | 退化 |

**引用率一个数字都没动，只是漏标的位置换了。** 这说明引用漏标是采样随机性，不是措辞问题：同一套规则、同一批题、同一个模型（温度 0.2），两次运行漏在不同的题上。

因此这句提示词被**回滚**。结论写在这里而不是删掉：**这类"每个事实句必须带编号"的约束不能只靠提示词，需要代码级校验**（输出后正则检查含数字的句子是否带编号，缺失则补标或重试）。这是下一步待做的事，不是已经做好的事。

### 真实问题二：文档外问题会被编造，且自带免责声明

同一次运行里，负样本"你们的股票代码是多少"，模型答：

> 我们公司的股票代码是 MU（中国东方航空股份有限公司）。这是通用航空知识，不在上传的文档中。

**前半句是编造的，后半句是免责声明。** 上一轮同一道题它答的是"不属于上传文档中的内容，无法从知识库检索到"。

这类输出比明显错误更危险：语气自信、还主动声明"不在文档中"，看起来像是诚实的边界说明，实际上是幻觉。当前提示词里"若检索无结果，可以给出行业通用规则但需标注"这条给了模型空间，是否要收紧需要单独实验，未在本次范围内。

### 真实问题三：模型会自己判定"这题不用查"

"充电宝可以托运吗"这条，模型判定为通用航空常识，**没有触发检索**，直接答"不可以托运，必须随身携带"，并主动声明"这是通用航空安全规定"。

内容是对的，但 `carryon_restrictions.txt` 里明确写了这条规则。问题在于口径：

- 按"用户体验"口径，答对了就算过，但会漏掉一类系统性风险
- 按"知识库客服"的定位，凡是文档覆盖的问题都应检索、应带出处，否则答案无法追溯

本项目采用严格口径：这条记为**漏检**，`tool_trigger_rate = 0.95`（19/20）。它揭示的漏检模式是：**模型对"看起来是常识"的问题会跳过检索**，而判断错的代价是答案没有出处。

### 复现方式

```bash
# 完整跑（真调模型，20 轮，1-3 分钟）
docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_answers.py

# 只改判定规则时重判（秒级，不调模型）
docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_answers.py --rejudge

# 取回明细
docker compose -f docker-compose.dev.yml exec app cat /tmp/answer_eval_results.json \
  > backend/app/eval_kit/answer_eval_results.json
```

### 已知局限

- 字符串匹配会漏掉"答对但换了说法"的情况（如把 `1.5%` 写成"百分之一点五"），这类需要人工复核而不是改字符串凑分。
- 20 条题的答案要点由作者自己标注，存在主观性；更严格的做法是双人标注 + 一致性检验。
- 只测单轮问答，未测多轮对话中的上下文指代（如"那超重呢"）。
