# 评测套件使用说明

<!-- 2027-01-02 校正：容器内路径改为 -m app.eval_kit.*，题数 35→58，期望 files=12 而非 13 -->

这一套东西用来回答一个问题：**这个 RAG 的检索准不准？**

## 目录

```
backend/app/eval_kit/
├── corpus/                 12 篇航空客服知识文档（待上传，每篇切 1 块）
├── questions.json          58 条评测题（38 单文档 + 14 多跳 + 6 负样本）
├── upload_corpus.py        批量上传语料到知识库
├── evaluate_retrieval.py   检索层：recall@1/3/5、MRR、多跳全中率、负样本通过率
├── evaluate_answers.py     答案层：关键事实命中、引用覆盖率、拒答（要真模型，不进 CI）
├── probe_guard.py          守卫探针
└── README_eval.md          本文件
```

## 位置与运行方式

代码在仓库的 `backend/app/eval_kit/`。`docker-compose.dev.yml` 把 `./backend/app` **只读**挂到容器内 `/app/app`，所以：

- 容器内的真实路径是 `/app/app/eval_kit/`，**不是** `/app/eval_kit/`（少一层 `app`）
- 运行一律用模块方式 `python -m app.eval_kit.<脚本>`，不用文件路径
- 挂载是只读的，脚本的所有输出都写 `/tmp`，不会回写仓库

## 第一步：上传语料

```
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec -T \
  -e EVAL_USER_EMAIL='你的邮箱' -e EVAL_USER_PASSWORD='你的密码' \
  app python -m app.eval_kit.upload_corpus
```

脚本会登录、逐篇上传、打印每个文件的结果，期望 12 个 `[ OK ]`。

上传完必须核对（指标的可信度全押在这一步）：

```
docker exec -it ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "select (select count(*) from chat_files) as files, (select count(*) from document_chunks) as chunks;"
```

**干净基线是 `files = 12`、`chunks = 12`。**

语料都是短条款，一篇正好切一块。所以 `chunks > files` 就意味着库里有大文档或重复文件混进来了——这时跑出来的指标不代表检索质量（实测过一次：一篇 196 分块的论文 PDF 让整个 recall 失准）。

某个文件 `chunks = 0` 说明解析失败，先查文件编码是不是 UTF-8。

## 第二步：跑评测

```
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec -T \
  -e EVAL_USER_EMAIL='你的邮箱' -e EVAL_USER_PASSWORD='你的密码' \
  app python -m app.eval_kit.evaluate_retrieval
```

输出分三段明细（单文档失败项、非 top-1 命中、多跳逐题与负样本）和一段汇总：

```
              chunks: 12
        single_count: 38
     multi_hop_count: 14
      negative_count: 6
            recall@1: 0.9474
            recall@3: 1.0
            recall@5: 1.0
                 mrr: 0.9693
   multi_hop_all_hit: 1.0
  negative_pass_rate: 0.5
```

明细同时写进容器内 `/tmp/eval_results.json`（可用 `EVAL_RESULT_PATH` 改路径）。取出来看：

```
docker compose -f docker-compose.dev.yml cp app:/tmp/eval_results.json ./eval_results.json
```

## 干净库基线（2027-01-02 实测，12 篇语料）

| 指标 | 基线值 | 说明 |
|---|---|---|
| `recall@1` | 0.9474 | 38 题里 36 题首位命中 |
| `recall@3` | 1.0 | |
| `recall@5` | 1.0 | |
| `MRR` | 0.9693 | |
| `multi_hop_all_hit` | 1.0 | 14/14，多跳题要求 2–3 篇同时进 top-5 |
| `negative_pass_rate` | 0.5 | 3/6，长期稳定值，**不是退化** |

没有这组对照，就看不出自己是变好还是变坏。**新结果先看 `chunks` 是不是 12**，不等就先清库，别急着改代码。

## 指标含义

| 指标 | 含义 | 怎么读 |
|---|---|---|
| `recall@1` | 正确文档排在第一位占的比例 | 用户最常只看第一条，这个最重要 |
| `recall@3` | 前三个里含正确文档的比例 | 反映模型能看到多少正确上下文 |
| `recall@5` | 前五个里含正确文档的比例 | 接近「最终回答能不能答对」的上限 |
| `MRR` | 正确文档排名倒数的均值 | 排第 1 记 1 分、第 2 记 0.5 分，越接近 1 越好 |
| `multi_hop_all_hit` | 多跳题的必需文档**全部**进 top-k 的比例 | 复合问题最容易在这里掉，掉了一定去看明细 |
| `negative_pass_rate` | 文档里没有答案的问题，top-1 距离大于阈值的比例 | 越高说明越不硬塞不相关文档 |

题型由 `questions.json` 的字段决定：`expected_doc` 是单文档题，`expected_docs` 是多跳题，两者都为空是负样本。脚本按 `expected` 列表长度分类，**长度 ≥ 2 才算多跳**，所以带一篇 `expected_docs` 的题会被算进单文档题（这正是 38 而不是 37 的原因）。

## 常见问题

**指标突然变差，先别改代码**，按顺序查三件事：

1. `chunks` 是不是 12（库里有没有大文档 / 重复文件）
2. 有没有同名文件传了两遍：

```
docker exec -it ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "select filename, count(*) from chat_files group by filename having count(*) > 1;"
```

3. 跑评测的是不是本次起的那个容器（旧容器会复用旧代码）

同名重复文件是最隐蔽的一种：两份几乎相同的向量互相占坑，单文档题常常看不出来，**多跳题会先掉**（它要求 2–3 篇同时挤进 top-5）。删掉重复行即可，分块会随文件级联删除：

```
docker exec -it ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "delete from chat_files where id = '<重复行的 id>';"
```

**登录失败**：脚本默认用 `admin@example.com` / `Admin123!`。本机 `make seed` 遇到账号已存在会直接跳过、不重设密码，所以默认证常常不对，用环境变量显式传：

```
docker compose -f docker-compose.dev.yml exec -T \
  -e EVAL_USER_EMAIL=you@example.com -e EVAL_USER_PASSWORD='YourPass' \
  app python -m app.eval_kit.upload_corpus
```

**`user not found`**：`questions.json` 里的 `user_email` 与登录账号不一致。

**分块数少于 12**：某几篇没入库。重跑上传脚本前先把 `/rag` 页面里的旧文件删掉，否则会留下同名记录（也就是上面说的互相占坑）。

**recall 很低（< 0.6）**：先看失败明细里 top-1 是哪个文档，判断是「语料表述太像导致混淆」还是「问题措辞与文档差距太大」。前者给文档补同义表述，后者把问题写得更贴近真实用户口吻。

<!-- 2027-01-02 答案层：本节的幂等标记，重复执行不会追加第二遍 -->

## 答案层评测（20 题，要真模型）

`answers_expected.json` 20 条，按 `must_contain` / `must_not_contain` 逐条判命中，
不跑检索指标，所以**不进 CI**（CI 里没有模型）。手工跑之前必须先关掉模拟航班数据源：

```
# backend/.env
FLIGHT_DATA_PROVIDER=off
docker compose -f docker-compose.dev.yml restart app
```

理由：`FLIGHT_DATA_PROVIDER=fake` 时 `MU5121` 的起飞时间和登机口来自 fixture
（`09:30` / `C12`），而语料里写的是规则（柜台在 C 岛 12–18 号、登机口起飞前 2 小时
可能调整）。开着模拟源跑答案层，工具值会混进本应由文档支撑的答案里，
`must_contain` 命中的是工具而不是检索，指标就不再代表检索+生成的质量。

## 航班实时值不在语料里（2027-01-02 起）

`corpus/flight_mu5121.txt` 只保留规则：值机柜台 `C 岛 12–18 号`、起飞前 45 分钟开始登机、
起飞前 20 分钟关闭登机口、登机口位置以航显屏为准且起飞前 2 小时可能调整。
**起飞时间、登机口号、航站楼由 `get_flight_status` 工具提供，文档里不再出现具体值。**

题库里这几题因此改了口径：

| 题 | 现在问什么 | 期望 |
| --- | --- | --- |
| Q1 | 值机柜台在哪个岛 | `12-18`（禁词 `B12` / `08:30`） |
| Q3 | 登机口会不会临时调整 | `调整`（禁词 `B12` / `08:30`） |
| Q36 | 超重费 + 柜台在哪 | 跨两篇 |
| Q48 | 轮椅柜台几点关、登机口几点关 | 跨三篇，不含 `B12` |

**判据：`flight_mu5121.txt` 里不该再出现具体登机口编号或起飞时刻。** 出现就说明又回到
「同一事实两个来源」——模型会挑文档里那个旧值答（实测过：答成 `08:30 / B12`，
而工具返回的是 `09:30 / C12`）。

另一个反面例子：语料备注里曾写「以航班动态查询为准」，本意是免责声明，结果被模型当成
可抄的结论，答成「未在文档中提供，请以航班动态为准」。**免责声明也不能写成结论句。**

## 答案层基线（2027-01-02，20 题，`FLIGHT_DATA_PROVIDER=off`）

| 指标 | 基线值 | 读法 |
| --- | --- | --- |
| `answer_accuracy` | `1.0` | 20/20 关键事实全中 |
| `citation_rate` | `1.0` | 每题至少一个编号 |
| `citation_miss_ids` | `[]` | 没有「引了却指不上」的题 |
| `negative_refused` | `通过` | 「股票代码是多少」仍走标准拒答 |
| `tool_trigger_rate` | `0.15` | 20 题里只有 3 题（Q1 / Q3 / Q14）模型自己调了检索 |

两个会让读数变味的地方，比数字本身重要：

**一、必须 `off`。** 开着 `fake` 跑同一套题会得到 `citation_rate 0.95`、
`citation_miss_ids [2]`：Q2 答的是「09:10」（工具返回 `09:30` 减 20 分钟），而工具值按设计
不挂编号（挂上就是悬空编号）。这不是回归，是数据源混进了本该由文档支撑的答案。

**二、`no_retrieval_ids` 17/20 是常态，不是异常。** 模型很少主动调 `search_documents`，
这 17 题的答案由出口的「代检索兜底」补齐，`backfilled_ids` 与它逐条对应，
`unexpected_no_retrieval_ids` 为空。也就是说：**答案质量目前主要由兜底检索保证，
不是由模型的检索决策保证**。这一句要和数字一起记，否则只看 `citation_rate 1.0`
会以为「模型很会检索」。

判据：重跑时 **`unexpected_no_retrieval_ids` 非空**才说明兜底没接住，那才要查；
`no_retrieval_ids` 变多本身不是退化信号。同理，`citation_miss_ids` 非空时先问一句
「这道题是不是工具答的」——工具值的答案按设计没有编号，把它记成引用缺失会把两种来源混成一个率。
