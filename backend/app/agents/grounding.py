"""Retrieval safety net for turns the agent answered without searching.

The evaluation shows two failure shapes with one root cause: the model decides on
its own that a question "doesn't need a lookup" and answers from general
knowledge (the pregnancy-week and power-bank cases, both of which the uploaded
documents actually cover), and for out-of-domain questions it answers from
general knowledge anyway, then bolts a disclaimer on the end (the stock-ticker
case). Prompt-level warnings changed neither behaviour.

So this module does it in code, after the answer exists and only when the turn
produced no retrieved chunks at all:

  1. retrieve once with the user's own question;
  2. if relevant chunks come back, answer again using those chunks as the only
     allowed source, and attach markers to the sentences;
  3. if nothing relevant comes back, refuse instead of letting the model fill the
     gap from general knowledge.

Why not refuse outright in step 3: refusing whenever retrieval is missing would
also refuse questions the documents do cover, turning "correct but unsourced" into
"wrong by policy". The probe is what distinguishes the two cases.

The DB session, embedding service and model are injected, so the decision logic
can be tested without a database.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from app.agents.citation_guard import (
    REFUSAL_TEXT,
    append_scope_caveat,
    best_distance,
    enforce_citations,
    has_citation_markers,
    is_refusal,
    looks_factual,
    split_sentences,
    strip_offdoc_sentences,
)

logger = logging.getLogger(__name__)

PROBE_TOP_K = 5

GROUNDING_INSTRUCTION = """系统上一轮没有检索文档就作答了，以下是系统代你补检得到的片段。
回答规则：
1. 只依据下面这些片段作答，不得使用片段之外的常识补全；
2. 每个含具体事实（数字、时间、费用、条件）的句子末尾标注它来自哪一段，例如 [1]；
3. 如果这些片段不足以回答，就直接说明上传的文档中没有相关内容，不要猜测。
"""

# 「把用户指去文档之外」的措辞：这类答案等于承认知识库里没有，却又把自己摆成
# 能查外部信息，是最容易骗过「是否声明文档中不包含」判分的形态。
_EXTERNAL_CHANNEL_HINTS = (
    "官网",
    "官方网站",
    "客服电话",
    "拨打",
    "证券交易所",
    "官方渠道",
    "自行查询",
    "去查",
    "联系航空公司",
    "咨询航空公司",
    "航空公司网站",
)
# 已经点明信息来源是上传文档的答案不改写：用户已经知道边界在哪。
_DOC_BOUNDARY_HINTS = (
    "上传的文档",
    "上传的",
    "文档中",
    "文档里",
    "知识库",
    "资料中",
    "文档不包含",
    "未收录",
    "没有收录",
    "未包含",
    "不包含",
    "未覆盖",
    "未提及",
    "暂无",
    "没有相关",
)


def declares_document_boundary(text: str) -> bool:
    """答案是否已说明信息来源是上传的文档。"""
    return any(hint in (text or "") for hint in _DOC_BOUNDARY_HINTS)


def redirects_to_external_channel(text: str) -> bool:
    """答案是否把用户指去官网/客服/交易所这类文档之外的渠道。"""
    return any(hint in (text or "") for hint in _EXTERNAL_CHANNEL_HINTS)


def refuses_deflection(output: str) -> bool:
    """没有编号、却把用户指去外部渠道、又没声明文档边界的答案应当拒答。

    注意先后顺序：带编号的答案一律放过——它有出处，指向的是文档里的片段；
    只有在「一条编号都没有」时，才说明这段回答和知识库无关，此时指路外部
    就等于承认该问题不属于知识库，应当以标准拒答收口。
    """
    if has_citation_markers(output):
        return False
    if declares_document_boundary(output):
        return False
    return redirects_to_external_channel(output)


def _to_uuid(raw: Any) -> UUID | None:
    if isinstance(raw, UUID):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return UUID(raw)
        except ValueError:
            return None
    return None


async def probe_chunks(
    user_input: str,
    user_id: Any,
    top_k: int = PROBE_TOP_K,
) -> list[dict[str, Any]]:
    """Retrieve once for the user's question; empty list on any failure."""
    parsed_id = _to_uuid(user_id)
    if parsed_id is None:
        logger.warning("grounding probe skipped: no usable user_id")
        return []

    # Imported lazily so this module stays importable in tests and outside the app.
    from app.db.session import get_db_context
    from app.repositories import document_chunk as chunk_repo
    from app.services import embedding as embedding_service

    try:
        vector = await embedding_service.embed_query(user_input)
        async with get_db_context() as db:
            rows = await chunk_repo.search_similar(
                db,
                query_embedding=vector,
                user_id=parsed_id,
                top_k=top_k,
            )
    except Exception as exc:  # noqa: BLE001 - never break the turn over the probe
        logger.warning("grounding probe failed: %s", exc)
        return []

    chunks: list[dict[str, Any]] = []
    for row in rows or []:
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        chunks.append(
            {
                "index": len(chunks) + 1,
                "filename": str(row.get("filename") or "未知文档"),
                "content": content,
                "distance": row.get("distance"),
            }
        )
    return chunks


def format_context(chunks: list[dict[str, Any]]) -> str:
    """Render chunks as numbered blocks the model can cite by number."""
    return "\n\n".join(
        f"[{chunk['index']}] 来源：{chunk['filename']}\n{chunk['content']}" for chunk in chunks
    )


_META_QUESTION_HINTS = (
    "你能做什么",
    "你能干什么",
    "你会什么",
    "你能帮我做什么",
    "你有什么功能",
    "你是谁",
    "你叫什么",
    "介绍一下你自己",
    "怎么用你",
)


def is_meta_question(text: str) -> bool:
    """自我介绍 / 能力询问：答案讲的是「我能帮你查什么」，天生没有文档出处。

    这类问题不进代检索与接地判定：重答里每句能力描述都会被算成无锚定的事实句，
    整篇被判成编造，于是「你能做什么」反而收到一句拒答。
    """
    compact = "".join((text or "").split())
    return any(hint in compact for hint in _META_QUESTION_HINTS)


def should_refuse(output: str) -> bool:
    """Refuse only an answer that actually claims something, never small talk."""
    if not output.strip() or is_refusal(output):
        return False
    return any(looks_factual(sentence) for sentence in split_sentences(output))


async def enforce_grounding(
    *,
    output: str,
    user_input: str,
    agent_context: dict[str, Any] | None,
    model: Any,
    system_prompt: str,
    meta: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Re-ground or refuse a turn that produced no retrieved chunks."""
    meta = dict(meta or {})
    meta.setdefault("refused", False)
    meta.setdefault("injected", 0)
    meta.setdefault("unsupported", [])
    meta.setdefault("regenerated", False)

    user_id = (agent_context or {}).get("user_id")
    chunks = await probe_chunks(user_input, user_id)
    meta["probe_chunks"] = len(chunks)
    meta["probe_best_distance"] = best_distance(chunks)

    if not chunks:
        if should_refuse(output):
            logger.warning(
                "grounding: probe returned nothing, refusing (probe=0)",
            )
            meta["refused"] = True
            meta["reason"] = "probe_empty"
            meta["unsupported"] = [
                sentence.strip()
                for sentence in split_sentences(output)
                if looks_factual(sentence)
            ]
            return REFUSAL_TEXT, meta
        logger.warning("grounding: probe=0, answer left untouched")
        return output, meta

    # 距离不参与判断。实测「确实该用那篇文档」的题里，最佳距离可能到 0.77（Q13）
    # 甚至 0.80（Q15 充电宝），而不相关的问题也可能落在 0.47。距离在这个语料上
    # 分不开相关与不相关，硬拿它当闸门只会把有文档覆盖的问题误拒。
    # 所以只要有片段就让模型基于片段重答，是否「片段答不了」交给内容判断，
    # 再用下面那道词重叠校验兜底。
    from langchain_core.messages import HumanMessage, SystemMessage

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(
            content=(
                f"{GROUNDING_INSTRUCTION}\n"
                f"--- 片段开始 ---\n{format_context(chunks)}\n--- 片段结束 ---\n\n"
                f"问题：{user_input}"
            )
        ),
    ]

    # 免费档模型会撞 429。这里一次失败就等于整道题退化成拒答（Q15 实跑），
    # 所以和评测脚本一样给退避，别让限流污染判据的结论。
    response = None
    for attempt in range(1, 4):
        try:
            response = await model.ainvoke(messages)
            break
        except Exception as exc:  # noqa: BLE001
            text_exc = f"{type(exc).__name__}: {exc}"
            throttled = "429" in text_exc or "TPM" in text_exc or "rate limit" in text_exc.lower()
            logger.warning(
                "grounding regeneration failed (attempt %d/3, %s): %s",
                attempt,
                "throttled" if throttled else "error",
                exc,
            )
            if attempt == 3:
                return output, meta
            await asyncio.sleep(15 if throttled and attempt == 1 else 35 if throttled else 5 * attempt)
    if response is None:
        return output, meta

    text = getattr(response, "content", "")
    if not isinstance(text, str):
        text = str(text)
    if not text.strip():
        return output, meta

    corrected, citation_meta = enforce_citations(text, chunks)
    meta.update(citation_meta)
    meta["regenerated"] = True

    # 兜底校验：重答里凡是含具体事实、却和这 5 个片段都对不上（重叠分不够）的句子，
    # 就是模型又拿常识补全了。一句都锚不住时直接换成拒答，不交给模型自觉。
    if is_refusal(corrected) or (meta["injected"] == 0 and meta["unsupported"]):
        logger.warning(
            "grounding: regenerated answer ungrounded (injected=%d unsupported=%d), refusing",
            meta["injected"],
            len(meta["unsupported"]),
        )
        meta["refused"] = True
        meta["reason"] = "ungrounded"
        return REFUSAL_TEXT, meta

    # 代检索重答这条链路同样要过句级审核：只在 guard_answer 里拦，
    # 重答出来的编造会绕过那一关（F1 实测就是从这里漏出来的）。
    corrected, dropped = strip_offdoc_sentences(corrected, chunks)
    if dropped:
        meta["dropped_sentences"] = dropped
        logger.warning(
            "grounding: dropped %d off-doc sentence(s) %r",
            len(dropped),
            [s[:40] for s in dropped],
        )

    corrected, scope_label = append_scope_caveat(corrected, chunks)
    if scope_label:
        meta["scope_caveat"] = scope_label
        logger.warning("grounding: scope caveat appended (%s)", scope_label)

    # 兜底拿到的片段不在任何工具消息里，前端老的反推逻辑看不到它们；
    # 把权威编号映射一并交出去，[n] 才能点开。拒答路径不写，
    # 免得拒答消息上也挂出「N 个来源」。
    meta["citations"] = [
        {
            "index": c["index"],
            "filename": c.get("filename") or "未知文档",
            "content": (c.get("content") or "")[:300],
        }
        for c in chunks
    ]
    meta["reason"] = "probe_relevant"
    logger.warning(
        "grounding: regenerated from probe (probe=%d best=%s injected=%d)",
        len(chunks),
        meta["probe_best_distance"],
        meta.get("injected", 0),
    )
    return corrected, meta
