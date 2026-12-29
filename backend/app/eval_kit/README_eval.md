# 评测套件使用说明

这一套东西用来回答一个问题：**这个 RAG 的检索准不准？**

## 目录

```
eval_kit/
├── corpus/                 12 篇航空客服知识文档（待上传）
├── questions.json          35 条评测题（32 条正样本 + 3 条负样本）
├── upload_corpus.py        批量上传语料到知识库
├── evaluate_retrieval.py   计算 recall@1/3/5、MRR
└── README_eval.md          本文件
```

## 前置

放在 `backend/eval_kit/`（backend 目录挂载进容器，容器内路径是 `/app/eval_kit/`）。

```
cd ~/ai_agent_app
curl -L -o eval_kit.zip "<下载链接>"
unzip -o eval_kit.zip -d backend/
ls backend/eval_kit/
```

## 第一步：上传语料

```
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/eval_kit/upload_corpus.py
```

脚本会登录、逐篇上传、打印每个文件的结果。期望 12 个 `[ OK ]`。

上传完成后核对：

```
docker exec -it ai_agent_app_db psql -U postgres -d ai_agent_app -P pager=off \
  -c "SELECT count(*) AS files, sum(chunks) AS chunks FROM (SELECT cf.id, count(dc.id) AS chunks FROM chat_files cf LEFT JOIN document_chunks dc ON dc.file_id=cf.id GROUP BY cf.id) t;"
```

期望 `files = 13`（12 篇新语料 + 原有的 airline.txt）、`chunks = 13`。

如果某个文件 `chunks = 0`，说明解析失败，检查文件编码是否为 UTF-8。

## 第二步：跑评测

```
cd ~/ai_agent_app && docker compose -f docker-compose.dev.yml exec app \
  python /app/eval_kit/evaluate_retrieval.py
```

输出包含三段明细（检索失败、非 top1 命中、负样本）和一段汇总：

```
           recall@1: 0.x
           recall@3: 0.x
           recall@5: 0.x
                mrr: 0.x
negative_pass_rate: 0.x
```

明细同时写入 `backend/eval_kit/eval_results.json`。

## 指标含义

| 指标 | 含义 | 怎么读 |
|---|---|---|
| `recall@1` | 第一个结果就是正确文档的比例 | 用户最常看到的就是第一条，这个最重要 |
| `recall@3` | 前三个结果里含正确文档的比例 | 反映模型能看到多少正确上下文 |
| `recall@5` | 前五个结果里含正确文档的比例 | 接近「最终回答能不能答对」的上限 |
| `MRR` | 正确文档排名的倒数均值 | 排第 1 记 1 分，第 2 记 0.5 分，越接近 1 越好 |
| `negative_pass_rate` | 对「文档里没有」的问题，top1 距离大于阈值的比例 | 越高说明越不会硬塞不相关文档 |

## 常见问题

**登录失败**：脚本默认用 `admin@example.com` / `Admin123!`，如不同则改环境变量：

```
docker compose -f docker-compose.dev.yml exec -e EVAL_USER_EMAIL=you@example.com \
  -e EVAL_USER_PASSWORD='YourPass' app python /app/eval_kit/upload_corpus.py
```

**`user not found`**：`questions.json` 里的 `user_email` 与你实际登录的账号不一致。

**分块数少于 12**：某几篇没入库，重跑上传脚本（会重复上传，产生同名记录，可先在 `/rag` 页面删掉旧的）。

**recall 很低（< 0.6）**：先看失败明细里 top1 是哪个文档，判断是「语料表述太像导致混淆」还是「问题措辞与文档差距太大」。前者可以补充文档里的同义表述，后者可以把问题写得更贴近真实用户口吻。
