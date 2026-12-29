# 面试可讲的 5 句话（每句配一条可当场复现的命令）

> 用法：面试前十分钟过一遍。每句话控制在 30 秒内说完，追问时再往下走一层。
> 每条都附一条命令 —— 不是用来当场跑给面试官看，是让你确信这句话背后的东西真实存在，讲的时候不心虚。

---

## 第 1 句：检索隔离写在 SQL 里，取不到用户就拒绝检索

**怎么说**

> "多租户的隔离我不放在应用层过滤，而是写进检索 SQL 的 `JOIN`。`search_similar` 必须传 `user_id`，SQL 里 `JOIN chat_files` 并强制 `WHERE cf.user_id = :user_id`，用 `JOIN` 不用 `LEFT JOIN`，保证没有归属文件的 chunk 物理上不可能被返回。另外工具函数取不到 `user_id` 时直接拒绝检索，不退化成查全库 —— 宁可答不出来，不能越权。"

**追问：怎么验证没越权？**

> "用了一个没有上传任何文档的账号问同一句话，答的是'文档中不包含'，没有泄露另一个账号的数据。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "user_id" backend/app/repositories/document_chunk.py
grep -n "current_user_id\|refuse" backend/app/agents/tools/search_documents.py
```

---

## 第 2 句：提示词是成段替换，不是拼接

**怎么说**

> "脚手架自带的系统提示词里写着 'You are a general-purpose assistant, not a document-lookup bot'，这句和 RAG 场景直接冲突，导致模型跳过检索、直接说'无法访问实时航班信息'。所以我把整个提示词换成了独立的航空客服版本，不拼接默认提示词，并明确规定检索前不许说无法获取，事实句末必须带 `[1]` 编号。"

**追问：换成专用提示词之后有什么变化？**

> "同一个问题，改之前答'我目前无法访问实时航班信息'，或者带引用但把'起飞前 20 分钟关闭登机口'改写成'建议提前 20 分钟到达机场'—— 后者更糟，是有引用编号的事实错误。改之后答 `B12[1]`、`20 公斤`、`1.5%[1]`，数字准确、时间语义没被改写。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "Citations\|not a document-lookup\|通用航空知识" backend/app/agents/prompts.py
```

---

## 第 3 句：会话记忆必须绑 thread_id，否则串台

**怎么说**

> "LangGraph 挂 `MemorySaver` 做会话记忆，如果 `thread_id` 用默认值 `"default"`，所有用户所有会话共享同一个 checkpoint —— 别人的对话会被拼进你的上下文。这是个很隐蔽的越权，因为界面上看起来一切正常。修法是把 `thread_id` 设成当前 `conversation_id`。"

**追问：怎么发现这个问题的？**

> "在数据库里看到 checkpoint 只有一条 id 叫 default 的记录，而会话有多个。"

**命令**

```bash
cd ~/ai_agent_app && grep -rn "thread_id" backend/app/services/agent_session.py | head
docker exec -it ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "SELECT thread_id, count(*) FROM checkpoints GROUP BY 1 ORDER BY 2 DESC;"
```

---

## 第 4 句：评测拆成三层，不是只算一个数字

**怎么说**

> "我把评测拆三层。第一层检索层：40 条标注题，32 条单文档题算 recall@k，5 条跨文档多跳题算'两篇文档是否同时进 top-k'，3 条负样本验证会不会硬塞不相关文档。结果是 recall@1 93.75%、recall@3 100%、多跳全命中 100%、负样本 3/3。第二层是答案层 —— 检索对了之后模型有没有照着答对，这一层我还没做，因为要人工标标准答案。第三层是参数层，靠对照实验定 `top_k`。"

**追问：为什么只测检索不测对话？**

> "因为要定位瓶颈在哪层。检索没命中的题答案一定错，检索命中了答案才可能对。分开测才知道是检索不行还是模型不会用材料。而且只测检索层可以不经 LangGraph，直接调 embedding 接口 + 复用生产环境那段 SQL，几秒钟跑完、完全可复现。"

**追问：为什么会有一条题不在第一位？**

> "Q1 问 MU5121 登机口，第一位是休息室文档，因为里面写了'B12 登机口对面乘扶梯'，字面重合。Q9 问单件行李最重多少公斤，第一位是额度文档，因为'公斤'密度更高。这两条我没去改语料凑指标，而是写进 README 当成语料交叉的案例 —— 真实系统里正确材料和相似材料本来就会互相干扰。"

**命令**

```bash
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_retrieval.py
```

---

## 第 5 句：top_k = 5 是做对照实验定出来的

**怎么说**

> "多跳题里有两条的第二个文档排在第 4 位。我把 `top_k` 从 5 降到 3 跑了一次，多跳全命中率从 100% 掉到 60%，而且 `airline.txt` 这种无关文档会挤进前三。所以 `search_documents` 固定 `top_k=5`：单文档题 3 就够，复合问题必须 5，再往上加会挤占模型的上下文预算。**刚好够，不是越多越好。**"

**追问：为什么不是 10？**

> "每多一条检索结果都会占模型的上下文预算，而且无关片段会稀释正确片段的注意力。5 是'能覆盖复合问题'的最小值，往上加没有收益证据，只有成本。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "top_k" backend/app/agents/tools/search_documents.py
# 对照实验：把 eval_kit/questions.json 的 top_k 改成 3 重跑，看 multi_hop_all_hit 掉到 0.6
```

---

## 附一：一条命令报全部数字

```bash
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_retrieval.py 2>&1 | tail -12
```

---

## 附二：简历怎么写

**一行版**

> 基于 FastAPI + LangGraph + pgvector 的航空客服 RAG Agent：实现用户级检索隔离（SQL 层 `JOIN` + fail-closed）与按需检索的引用可追溯回答，自建 40 条标注题评测，recall@3 = 100%、跨文档多跳全命中 = 100%、MRR = 0.969。

**三条 bullet 版**

- 检索隔离下沉到 SQL 层（`JOIN chat_files` + `WHERE user_id`），工具取不到用户上下文时 fail-closed 拒绝检索，用无文档账号反向验证不越权
- 自建 12 篇语料 + 40 条标注题的离线评测（32 单文档 / 5 跨文档多跳 / 3 负样本），recall@1 93.75%、recall@3 100%、多跳全命中 100%、MRR 0.969
- 用 top_k 对照实验（5 vs 3）确定参数：多跳全命中由 100% 降至 60%，据此固定 `top_k = 5` 并记录权衡

---

## 附三：可能被问倒的四个问题，先想好

**Q：你这个和直接调 OpenAI 的 RAG 有什么区别？**
> "区别在控制权。检索 SQL、隔离策略、提示词、切块、评测集都是我自己写的，所以我能说清每一步为什么这么做、改一个参数会影响什么。用现成方案我给不出这些数字。"

**Q：为什么不用向量数据库（Milvus/Chroma）？**
> "文档量和并发都很小，pgvector 直接在已有的 PostgreSQL 里加一个索引就够了，少一个组件、少一处一致性风险。HNSW 索引已经建好，量级上去了再考虑迁移。"

**Q：负样本测试的意义是什么？**
> "向量检索永远返回 top-k，所以文档里没有的问题也会带回一个最相似的块。负样本测的就是'会不会硬塞'。我设了距离阈值 0.45，3 条都高于阈值；但其中一条只高出 0.02，所以真正的防线是提示词里'文档中不包含就直说'的约束，那条我用无文档账号实测过。"

**Q：多跳题只有 5 条，够吗？**
> "不够，所以我写进 README 的已知局限了：5 条都是两文档两事实，没覆盖三篇以上或需要推理链的问题。它的作用是给出方向性判断 —— 单轮 top_k=5 能覆盖两跳，再复杂的要做查询分解，那是下一步。"

---

## 附四：一句话总结整个项目

> "这是一个我能解释每一个参数、每一个数字、每一处局限从哪来的 RAG Agent —— 而不只是一个能跑起来的 demo。"
