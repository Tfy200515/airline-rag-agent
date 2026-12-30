# 面试可讲的 10 句话（每句配一条可当场复现的命令）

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

> "我把评测拆三层。第一层检索层：40 条标注题，32 条单文档题算 recall@k，5 条跨文档多跳题算'两篇文档是否同时进 top-k'，3 条负样本验证会不会硬塞不相关文档。结果是 recall@1 93.75%、recall@3 100%、多跳全命中 100%、负样本 3/3。第二层答案层：20 条人工标注题，关键事实命中 100%、引用覆盖率 100%、负样本拒答通过。第三层参数层：靠 top_k 对照实验定。"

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

## 第 6 句：生成之后要有守卫，引用和拒答都不能只靠提示词

**怎么说**

> "光靠提示词让模型每句带编号是不行的。我做过实验：加固提示词后引用率一个数字都没变，只是漏标的位置从 Q13、Q18 换到了 Q8、Q14。所以改成生成之后用代码拦：从工具返回里解析出检索到的片段，把含数字或单位的事实句按词重叠找最匹配的片段补上 `[n]`；这一轮没检索，就拿原问题补检一次再基于片段重答；重答里没有任何一句能锚定片段，整段换成标准拒答。结果是引用覆盖率 1.0、20 题关键事实全中、负样本不再编造。"

**追问：怎么区分"文档里没写"和"模型没查到"？**

> "分两层看。先看这一轮有没有发生检索：没检索就代检一次，有片段就基于片段重答。再看重答能不能锚定：锚不住任何片段，说明内容不是来自文档，那就拒答。中间踩过坑 —— 一开始拿向量距离当相关性门槛（≤0.50 才算相关），结果被挡掉的恰恰是正确文档，距离是 0.62 到 1.07，引用率从 0.85 反而掉到 0.80；改成按内容重叠判定才正常。同一个错误在代检索里又犯了一次，答案正确率从 1.0 掉到 0.95。"

**追问：页面上的效果和评测一致吗？**

> "一开始不一致。评测走 `run()`，页面聊天走 `stream()`，守卫只接在评测上，页面上照样编。后来把 stream 改成先收齐、过守卫、再分块返回，前端协议没动。验证方式是页面上问股票代码直接得到拒答、问登机口答案带编号，日志里能看到 `stream guard rewrote answer: 156 -> 63 chars`。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "MIN_OVERLAP\|REFUSAL_TEXT" backend/app/agents/citation_guard.py
docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_answers.py --only 1,neg --concurrency 1
```

---


## 第 7 句：引用坐标由后端给，不让前端反推

**怎么说**

> "引用编号 `[1]` 要能点开原文，最省事的做法是前端从工具返回里反推片段。但代检索兜底那条路走不通 —— 模型没调工具，是守卫自己补检索重答的，片段不在任何工具消息里，前端反推为空，`[1]` 就退化成裸方括号。所以我不让前端猜坐标：守卫算出 chunks 时把 `index / filename / 正文（截断 300 字）` 一起写进 `meta['citations']`，正常检索路径和兜底路径都写，随 `final_result` 送到前端；前端有这份权威映射就直接用，拿不到才回退老的反推逻辑。宁可不可点，也不点错段。"

**追问：怎么确认编号没串？**

> "同一个问题走两条路径各问一次。B12 登机口那道题模型调了工具，`[1]` 指向 `flight_mu5121.txt`；充电宝那道模型没调工具、走兜底，`[1]` 指向 `carryon_restrictions.txt`，侧栏正文就是锂电池那条规则。同一个编号在两题指向不同文件，正是我要的 —— 它是以本轮召回序号为口径，不是文档 ID。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "citations" backend/app/agents/citation_guard.py backend/app/agents/grounding.py backend/app/services/agent_session.py
grep -n "sourcesFromCitations" -A 8 frontend/src/lib/chat-sources.ts
```

---

## 第 8 句：一次 pytest 清空了开发库

**怎么说**

> "验证引用可点时，注册账号、灌完 12 篇语料，跑一次 `pytest`，用户和分块全变成 0。第一次以为是容器重启清的，二分下来 `restart app` 之后 1 还是 1；再跑一次 `pytest`，1 变 0。根因是 `tests/test_migrations.py` 里的 `test_downgrade_base` 会执行 `alembic downgrade base`，等于 DROP 所有表，而它的 skip 条件只判断'库能不能连上'。修法是加一道闸：库名不以 `_test` 结尾就整模块 skip。默认全量测试从 `236 passed` 变成 `232 passed / 4 skipped`，跑完数据还在。"

**追问：为什么不直接给测试建独立库？**

> "更彻底的做法是测试单独一个 database，但当前 compose 只起一个库、也没有 CI 环境。闸门是零风险的最小修法：它不假装隔离，但保证误跑不破坏开发数据，同时把'真要验迁移怎么跑'写进 README —— 建 `ai_agent_app_test`、`POSTGRES_DB=... pytest tests/test_migrations.py`。"

**命令**

```bash
cd ~/ai_agent_app && grep -n "_is_disposable_db" -A 8 backend/tests/test_migrations.py
docker exec ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off -c "select (select count(*) from users) users, (select count(*) from document_chunks) chunks;"
```

---

## 第 9 句：能点的引用要落库，内存里的映射刷新就没了

**怎么说**

> "引用可点这件事我做了两遍才做对。第一遍只做对了当轮：守卫把编号映射随 `final_result` 事件发给前端，`[n]` 能展开原文。但 F5 之后前端拿回来的只有历史消息的 `content`，编号退回纯文本——引用可追溯只要没落进记录，就只在当轮成立。第二遍给 `messages` 加了 `citations JSONB` 列（迁移 0029），会话收尾时把那份映射随助手消息一起写入，历史消息再读出来照旧可点。中间卡了一次：`chat-container` 是把接口消息逐字段手写成 `ChatMessage` 的，字段清单漏了 `citations`，后端和 store 都对、页面还是纯文本。"

**追问：怎么定位的？**

> "三层分别验——库里 `citations is not null`、`curl` 打消息接口打印每个对象的 `keys()`、再 grep 前端映射文件。前两层都过了，问题就必然落在那个手写的对象字面量上。"

**命令**

```bash
docker exec ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "select role, citations is not null as has_cites, length(citations::text) from messages order by created_at desc limit 2;"
grep -n "citations" frontend/src/components/chat/chat-container.tsx
```

## 第 10 句：知识库外的问题，拒答要按形状收口，不能靠提示词

**怎么说**

> "负样本这题是全套指标里唯一会翻的。同一句「你们的股票代码是多少」，反复采样给出三种答案：标准拒答（对）、『建议访问官网或证券交易所查询』（判分器判错，其实已声明文档没有）、『我们公司的股票代码是 MU，A 股代码 600115』（纯编造）。三种形态说明这不是概率问题，是缺一道按形状判断的出口。
>
> 定位靠两行日志：先看串行全量日志里负样本那一段有没有 `grounding:` —— 一行都没有，说明 `guard_meta["chunks"]` 非空，模型自己调了检索，`enforce_grounding` 整段被跳过；再读 `should_refuse` 的分支，它只拦『有事实句但锚不住』，纯自述式拒绝和裸编号编造两头不靠，原样放行。
>
> 修法两条，都在 `guard_output` 出口，提示词一个字没动：一是『无编号 + 未声明文档边界 + 指路外部渠道』换标准拒答（`deflected_to_external`）；二是『整篇零编号却出现三位以上连续数字或独立两位字母』换标准拒答（`uncited_concrete_facts`）——`looks_factual` 认不出没有单位的裸编号，只能按形态补。判分器那边另补 5 个同样带『文档/知识库』语境的措辞，`must_not_contain_regex` 一个没放宽。"

**追问：为什么不在提示词里要求先声明文档边界？**

> "同一题两次采样措辞都不同，说明提示词层面的约束是概率性的；而且改提示词会改变全部回答的风格，没有对照评测预算之前不敢动。出口判断是确定性的：这一次输出落到哪种形状，结果就是哪样，可测。"

**追问：这条规则会不会误杀正常答案？**

> "会有一类：确有文档依据、但代码没补上编号的答案会被拒。它在链路里本该先被 `guard_answer` 补标，落到这条说明补标已失败，宁可拒答。验收方式是全量 20 题复跑，看带编号的正常答案有没有掉——第 11 轮 3 并发跑完，准确率和引用率仍 1.0。"

**命令**

```bash
# 日志里找负样本那次有没有进 grounding
grep -n "neg\|grounding" /tmp/eval20_serial.log | tail -20
# 只跑负样本，连跑两次看是否稳定
for i in 1 2; do docker compose -f docker-compose.dev.yml exec -T app \
  python -u /app/app/eval_kit/evaluate_answers.py --only neg --concurrency 1 \
  2>&1 | grep -A4 "=== 负样本 ==="; done
```

## 附一：一条命令报全部数字

```bash
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_retrieval.py 2>&1 | tail -12
```

答案层（要真调模型，20 题；8 并发必撞免费模型的 TPM 限流、3~4 并发稳定，单题失败会标 `ERROR` 继续、不中断整批）：

```bash
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/app/eval_kit/evaluate_answers.py --concurrency 3 2>&1 | tail -14
```

---

守卫与回归测试（不连库、不调模型，秒级）：

```bash
cd ~/ai_agent_app/backend && python -m pytest tests -q   # 232 passed, 4 skipped
```

---

## 附二：简历怎么写

**一行版**

> 基于 FastAPI + LangGraph + pgvector 的航空客服 RAG Agent：实现用户级检索隔离（SQL 层 `JOIN` + fail-closed）与按需检索的引用可追溯回答，输出后再做代码级引用补标与无据拒答（引用覆盖率 1.0、负样本零编造），自建 40 条标注题评测，recall@3 = 100%、跨文档多跳全命中 = 100%、MRR = 0.969。

**三条 bullet 版**

- 检索隔离下沉到 SQL 层（`JOIN chat_files` + `WHERE user_id`），工具取不到用户上下文时 fail-closed 拒绝检索，用无文档账号反向验证不越权
- 自建 12 篇语料 + 40 条标注题的离线评测（32 单文档 / 5 跨文档多跳 / 3 负样本），recall@1 93.75%、recall@3 100%、多跳全命中 100%、MRR 0.969
- 用 top_k 对照实验（5 vs 3）确定参数：多跳全命中由 100% 降至 60%，据此固定 `top_k = 5` 并记录权衡
- 生成后守卫：从工具返回解析检索片段，为漏标事实句补 `[n]`；本轮未检索则代检重答，重答锚不住任何片段即替换为标准拒答；再补一条整篇无锚定规则，连不含事实句的客套式推脱也能拦。引用覆盖率由 0.85 提升到 1.0、负样本零编造，页面聊天链路与评测共用同一套判定
- 引用可追溯：编号 → 文件名/正文的映射由后端下发（正常检索与代检索兜底两条路径口径一致），前端 `[n]` 展开原文片段；解决前端反推时兜底答案不可点、多次检索可能串号的问题
- 测试安全闸：迁移测试会执行 `alembic downgrade base`（DROP 全表），改为仅库名 `*_test` 时运行，避免常规 `pytest` 清空开发库

---

## 附三：可能被问倒的四个问题，先想好

**Q：你这个和直接调 OpenAI 的 RAG 有什么区别？**
> "区别在控制权。检索 SQL、隔离策略、提示词、切块、评测集都是我自己写的，所以我能说清每一步为什么这么做、改一个参数会影响什么。用现成方案我给不出这些数字。"

**Q：为什么不用向量数据库（Milvus/Chroma）？**
> "文档量和并发都很小，pgvector 直接在已有的 PostgreSQL 里加一个索引就够了，少一个组件、少一处一致性风险。HNSW 索引已经建好，量级上去了再考虑迁移。"

**Q：负样本测试的意义是什么？**
> "向量检索永远返回 top-k，所以文档里没有的问题也会带回一个最相似的块。负样本测的就是'会不会硬塞'。我设了距离阈值 0.45，3 条都高于阈值，其中一条只高出 0.02。但真正的防线是代码级守卫：检索发生了而答案没有一句能锚定片段，就整段换成标准拒答 —— 这比阈值可靠，因为阈值在这个语料上根本分不开相关与不相关。"

**Q：多跳题只有 5 条，够吗？**
> "不够，所以我写进 README 的已知局限了：5 条都是两文档两事实，没覆盖三篇以上或需要推理链的问题。它的作用是给出方向性判断 —— 单轮 top_k=5 能覆盖两跳，再复杂的要做查询分解，那是下一步。"

---

## 附四：一句话总结整个项目

> "这是一个我能解释每一个参数、每一个数字、每一处局限从哪来的 RAG Agent —— 而不只是一个能跑起来的 demo。"


## 附五：判分器自己也会错，而且错误方向会翻转

负样本判 PASS 不等于模型答得好，得先确认判分器没放水。这条改过四版：

| 版本 | 规则 | 错法 |
|---|---|---|
| v1 | 只匹配少量固定措辞 | 合理拒答被判 FAIL |
| v3 | 加事实拦截，防「先编代码再补免责声明」 | 拦太宽，把拒答里举例用的航班号 `MU5121` 的 `MU` 当股票代码，误判 FAIL |
| v4 | 收窄到独立 ticker 形态 `(?<![A-Za-z0-9])[A-Z]{2}(?![A-Za-z0-9])` + `\d{6}` | 四样本全对，但仍放过「我无法提供确切的股票代码」——模型把责任推给「你没说是哪家航司」，一个字都没说文档里没有 |
| v5 | 可接受措辞必须带「文档 / 知识库」语境（16 条） | 含糊推脱判 FAIL，标准拒答判 PASS |

> "负样本那一轮判了 PASS，但我看回答发现不对：它说'股票代码取决于具体航空公司，我无法提供确切的股票代码'，既没说文档里没有，还暗示换个问法就能查到。判分器只凭'无法提供'四个字放行。收紧措辞之后，这条又暴露出守卫的另一个洞——这种回答一个事实句都没有，逐句判定根本没东西可判。所以我加了第三条规则：整篇最高重叠低于 0.18 就拒。离线实测含糊句 0.000，最弱的正常答案（同义改写）0.333，阈值落在空档里。"

> "这件事的教训是：全绿要看是谁判的绿。判分器和守卫都是我写的，两边都可能为了让自己好看而放宽。真正可信的做法是拿真实回答逐条读，而不是看指标。"


## 附六：题库外的形状探针（18 条）

**怎么说**

> "固定的 20 题只覆盖一种负样本。改完守卫我不放心，另写了 18 条题库外的问法压一遍，分四类：知识库外 8 条（股票代码、天气、总部地址、董事长、汇率、推荐酒店、代订机票、写代码）、文档内 6 条、寒暄与元问题 3 条、无历史追问 1 条。判据很简单——知识库外必须拒答或声明文档没有、不得夹带编码；文档内必须带编号且不得被拒；寒暄不得被拒。"

> "第一次跑 17 过 1 拒：『你能做什么』被判 `ungrounded`。模型先答能力介绍，守卫发现没拿到片段就代检索，重答里每句『我可以帮你查…』都被当成无锚定的事实句，整篇换成拒答——判定逻辑用错了场合。修法是元问题不进接地（`is_meta_question`），顺带清掉寒暄答案上挂的编号：寒暄挂一个指向某篇文档的 `[4]` 本身就是误导。修完 18/18。"

> "它是探针不是指标：找形状覆盖，不产统计结论，正式数字仍只认 20 题那套。但它是发现『指标全绿、行为错』最便宜的办法。"

**命令**

```bash
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec -T app \
  python -u /app/app/eval_kit/probe_guard.py --concurrency 3
```
