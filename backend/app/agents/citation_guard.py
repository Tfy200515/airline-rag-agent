"""Post-generation citation guard.

The prompt asks the model to put a ``[n]`` marker after every factual sentence,
but in practice it forgets on some sentences and the miss location moves between
runs, so prompt-level enforcement is not reliable. This module enforces the rule
in code instead: it re-reads the retrieval results that are already in the
message list, finds factual sentences that came back without a marker, and
attaches the marker of the best-matching chunk.

Pure text processing: no model calls, no database access, so it can be reused by
both the non-streaming ``run()`` path and (later) the streaming session path.

Refusal handling lives here too, but is disabled by default: refusing whenever
no chunk was retrieved would also refuse questions the knowledge base *can*
answer whenever the model simply declined to search, so it must be paired with a
forced re-retrieval pass before it can be switched on.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger(__name__)

# Turning this on logs every decision at WARNING level, which survives the
# project's current logging config (root level is effectively WARNING).
#   docker compose -f docker-compose.dev.yml exec -e CITATION_GUARD_DEBUG=1 app ...
DEBUG = os.getenv("CITATION_GUARD_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


def _debug(message: str, *args: Any) -> None:
    if DEBUG:
        logger.warning("citation_guard: " + message, *args)


# Cosine distance above which a chunk counts as irrelevant. Validated against
# the negative samples in eval_kit (0.47 - 0.65); a chunk at 0.50 or closer is
# treated as usable evidence.
RELEVANCE_MAX_DISTANCE = 0.50

# Sentences shorter than this are connective text ("另外，", "需要注意的是"),
# not claims worth a marker.
MIN_CLAIM_LENGTH = 8

# Minimum fraction of the sentence's character bigrams that must also appear in
# the chunk before we dare attach that chunk's marker. Below this we leave the
# sentence alone rather than attach a wrong source.
MIN_OVERLAP = 0.18
# 裸句（无编号）想被认定「有出处」的门槛比补标高得多。短列表项靠同主题词
# 的词面撞车就能到 0.2 以上（「宠物/提前/检疫/许可/申请」全都出现在
# pet_transport.txt 里），却一个字都不在文档中。
STRICT_ANCHOR = 0.45

# 与片段近乎逐字重合的句子：即便没有数字和单位、looks_factual 认不出来，
# 也说明它是复述条款而不是模型自己编的。只用于补标，不参与拒答判定。
QUOTE_OVERLAP = 0.50

REFUSAL_TEXT = (
    "抱歉，你上传的文档中没有能回答这个问题的内容。\n\n"
    "你可以在「知识库」页面上传相关文档后再问我，或者换一种问法描述你要查的内容。"
)

_CITATION_RE = re.compile(r"\[\d+\]")


def has_citation_markers(text: str) -> bool:
    """答案里是否已经带 [n] 形式的引用编号。"""
    return bool(_CITATION_RE.search(text or ""))


# 具体事实的"裸形态"：三位以上数字（股票代码、航班号、金额、时刻），
# 或独立的两位大写字母（航司代码 MU/CA）。这两类出现在答案里就等于在报事实，
# 一条 [n] 都没有就说明它没有出处，不能放行。
# 注意 MU5121 这类连写不算：后面的数字让 [A-Z]{2} 的后视断言失败。
_CONCRETE_FACT_RE = re.compile(r"\d{3,}|(?<![A-Za-z0-9])[A-Z]{2}(?![A-Za-z0-9])")


def grounded_by_tool_only(meta: dict[str, Any]) -> bool:
    """这一轮只有工具证据：答案里的数字是工具返回的，不是凭空报的。"""
    return bool(meta.get("tool_only_evidence"))


def has_uncited_concrete_facts(text: str) -> bool:
    """答案里有没有具体数字/编号，却一条引用编号都没有。"""
    text = text or ""
    if has_citation_markers(text):
        return False
    return bool(_CONCRETE_FACT_RE.search(text))


# A piece that is nothing but citation markers, e.g. the "[1]\n" that follows a
# full stop — models write "……。[1]" far more often than "……[1]。".
_CITATION_ONLY_RE = re.compile(r"^\s*(?:\[\d+\][\s,，、;；]*)+$")
_SENTENCE_END = "。！？!?\n；;"
_UNITS = (
    "公里",
    "公斤",
    "厘米",
    "小时",
    "分钟",
    "周岁",
    "岁",
    "元",
    "天",
    "个月",
    "毫升",
    "倍",
    "次",
    "楼",
    "号",
    "点",
    "％",
    "%",
    "Wh",
    "ml",
)
_REFUSAL_HINTS = (
    "没有找到",
    "未找到",
    "无法回答",
    "不在上传的文档",
    "不在文档中",
    "没有相关",
    "无法确定",
    "文档中没有",
    "没有提及",
    "不包含",
    "无法从文档",
    "没有公开",
    "无法从上传的文档",
    "无法获取",
    "未涵盖",
    "查不到",
)
# Words that make an overlap match meaningless, because they show up in almost
# every chunk and in almost every answer.
_STOP_BIGRAMS = {
    "航班",
    "旅客",
    "可以",
    "需要",
    "如果",
    "以及",
    "或者",
    "但是",
    "这个",
    "以下",
    "我们",
    "你们",
    "什么",
    "如何",
    "怎么",
    "根据",
    "文档",
    "规定",
    "按照",
}


def is_refusal(text: str) -> bool:
    """True when the text as a whole is a refusal rather than an answer.

    A refusal *hint* alone is not enough: hallucinated answers often bolt a
    disclaimer on the end ("……这是通用航空知识，不在上传的文档中"), so the text
    only counts as a refusal when it carries no checkable claim at all.
    """
    if not any(hint in text for hint in _REFUSAL_HINTS):
        return False
    return not any(looks_factual(sentence) for sentence in split_sentences(text))


def parse_tool_payload(content: Any) -> dict[str, Any] | None:
    """Decode a tool message payload into a dict.

    ``ToolNode`` serialises a dict return value differently across LangGraph
    versions: sometimes a JSON string, sometimes ``str(dict)`` with single
    quotes. Try both, plus the already-decoded case.
    """
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        return None
    text = content.strip()
    if not text.startswith("{"):
        return None
    for loader in (json.loads, ast.literal_eval):
        try:
            data = loader(text)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
        if isinstance(data, dict):
            return data
    return None


FLIGHT_CHUNK_PREFIX = "航班动态"

#: 航班工具返回值里要写进片段的字段与中文标签。标签是给模型看的措辞：
#: 答案里说「计划起飞 09:30」时，与片段文本的逐字重合足够高，句级审核才留得住。
_FLIGHT_FACT_LABELS: tuple[tuple[str, str], ...] = (
    ("status", "状态"),
    ("dep_scheduled", "计划起飞"),
    ("dep_estimated", "预计起飞"),
    ("dep_actual", "实际起飞"),
    ("dep_terminal", "航站楼"),
    ("dep_gate", "登机口"),
    ("arr_scheduled", "计划到达"),
    ("arr_estimated", "预计到达"),
    ("arr_terminal", "到达航站楼"),
    ("delay_minutes", "延误分钟"),
)

#: 答案里已经认过这件事就不再补，避免"模拟数据"说两遍。
_DISCLOSURE_RE = re.compile(r"模拟|演示|simulat", re.IGNORECASE)

SIMULATED_DISCLOSURE = "（以下为模拟演示数据，不是真实航班状态。）"


def flight_chunk_from_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Turn a flight-status tool result into a chunk the guard can actually see.

    Why a chunk rather than a special case: the export guard answers "was this
    grounded" by looking at retrieved chunks. A live tool result is not a
    document, so without this the turn looks ungrounded and 代检索重答 rebuilds
    the answer from documents — silently throwing the live values away.

    ``distance`` is 0.0 on purpose: the tool is the authoritative source for the
    fields it returns, so it must always count as relevant evidence.
    """
    if not payload.get("found"):
        return None
    number = str(payload.get("flight_number") or "").strip()
    if not number:
        return None
    facts = [number]
    for key, label in _FLIGHT_FACT_LABELS:
        value = payload.get(key)
        if value is None or value == "":
            continue
        facts.append(f"{label} {value}")
    simulated = bool(payload.get("simulated"))
    filename = f"{FLIGHT_CHUNK_PREFIX}（模拟数据）" if simulated else FLIGHT_CHUNK_PREFIX
    return {
        "filename": filename,
        "content": "，".join(facts) + "。",
        "distance": 0.0,
        "simulated": simulated,
        # 不是文档：补标、导出引用列表时都要跳过它。
        "synthetic": True,
    }


def extract_chunks(messages: Iterable[Any]) -> list[dict[str, Any]]:
    """Collect retrieved chunks from every tool message, in retrieval order.

    Duplicates (the same chunk retrieved twice by two searches) keep only their
    first occurrence so the numbering the model saw stays valid.
    """
    chunks: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    flights: list[dict[str, Any]] = []

    for message in messages:
        if getattr(message, "type", None) != "tool":
            continue
        payload = parse_tool_payload(getattr(message, "content", None))
        if not payload:
            continue

        # 航班工具没有 results 键：它返回的是 found / dep_gate / delay_minutes 这类
        # 平铺字段。不在这里合成一个片段，这一轮对守卫就等于"什么都没检索到"。
        flight_chunk = flight_chunk_from_payload(payload)
        if flight_chunk is not None:
            key = (flight_chunk["filename"], flight_chunk["content"])
            if key not in seen:
                seen.add(key)
                flights.append(flight_chunk)
            continue

        results = payload.get("results")
        if not isinstance(results, list):
            continue
        for item in results:
            if not isinstance(item, dict):
                continue
            body = str(item.get("content") or "").strip()
            if not body:
                continue
            filename = str(
                item.get("filename") or item.get("file_name") or item.get("source") or "未知文档"
            )
            key = (filename, body)
            if key in seen:
                continue
            seen.add(key)
            distance = item.get("distance")
            chunks.append(
                {
                    "index": len(chunks) + 1,
                    "filename": filename,
                    "content": body,
                    "distance": float(distance) if isinstance(distance, (int, float)) else None,
                }
            )
    # 航班片段排在文档之后：文档编号必须保持模型在正文里看到的 1..N，
    # 插在前面会把所有文档编号顶掉一位，'有编号但引错片段'就是这么来的。
    for item in flights:
        chunks.append({"index": len(chunks) + 1, **item})
    return chunks


def best_distance(chunks: list[dict[str, Any]]) -> float | None:
    """Smallest cosine distance among the retrieved chunks, if known."""
    known = [c["distance"] for c in chunks if c.get("distance") is not None]
    return min(known) if known else None


def has_relevant_chunks(
    chunks: list[dict[str, Any]],
    max_distance: float = RELEVANCE_MAX_DISTANCE,
) -> bool:
    """True when at least one chunk is close enough to count as evidence."""
    if not chunks:
        return False
    distance = best_distance(chunks)
    if distance is None:
        return True
    return distance <= max_distance


def split_sentences(text: str) -> list[str]:
    """Split keeping the original punctuation so the text can be rejoined as-is.

    A trailing marker group ("……。 [1]") is glued back onto the sentence it
    belongs to, so a sentence that already ends in a citation is not counted as
    bare and does not get a second marker.
    """
    raw: list[str] = []
    buffer = ""
    for char in text:
        buffer += char
        if char in _SENTENCE_END:
            raw.append(buffer)
            buffer = ""
    if buffer:
        raw.append(buffer)

    sentences: list[str] = []
    for piece in raw:
        if sentences and _CITATION_ONLY_RE.match(piece):
            sentences[-1] += piece
            continue
        sentences.append(piece)
    return sentences


def looks_factual(sentence: str) -> bool:
    """Heuristic: does this sentence make a checkable claim?"""
    core = sentence.strip()
    if len(core) < MIN_CLAIM_LENGTH:
        return False
    if any(char.isdigit() for char in core):
        return True
    if re.search(r"[A-Z]{1,3}\d", core):  # flight number, gate, terminal
        return True
    if re.search(r"(?<![A-Za-z])[A-Z]{2,}(?![a-z])", core):  # MU, FFP, VIP
        return True
    return any(unit in core for unit in _UNITS)


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[\s\W_]+", "", text)
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)} - _STOP_BIGRAMS


def overlap_score(sentence: str, chunk_text: str) -> float:
    """Share of the sentence's bigrams that also occur in the chunk."""
    sentence_grams = _bigrams(sentence)
    if not sentence_grams:
        return 0.0
    chunk_grams = _bigrams(chunk_text)
    if not chunk_grams:
        return 0.0
    return len(sentence_grams & chunk_grams) / len(sentence_grams)


def best_match(
    sentence: str,
    chunks: list[dict[str, Any]],
) -> tuple[int | None, float]:
    """Best supporting chunk for this sentence, with its overlap score.

    Distance is deliberately not consulted here: cosine distance says whether a
    chunk was close in embedding space, which is a weak signal at the sentence
    level (a right chunk can sit at 0.55 while a wrong one sits at 0.47). What
    decides attribution is the character-bigram overlap between this sentence
    and this chunk.
    """
    best_index: int | None = None
    best_score = 0.0
    for chunk in chunks:
        score = overlap_score(sentence, str(chunk.get("content") or ""))
        if score > best_score:
            best_index = int(chunk["index"])
            best_score = score
    return best_index, best_score


def insert_marker(sentence: str, index: int) -> str:
    """Put ``[index]`` just before the sentence's final punctuation."""
    marker = f"[{index}]"
    stripped = sentence.rstrip()
    trailing = sentence[len(stripped) :]
    for end in _SENTENCE_END:
        if stripped.endswith(end):
            return stripped[: -len(end)] + marker + end + trailing
    return stripped + marker + trailing


def enforce_citations(
    output: str,
    chunks: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Attach markers to factual sentences that came back bare."""
    meta: dict[str, Any] = {"injected": 0, "unsupported": [], "kept": 0, "quoted": 0}
    # 工具返回的值不是文档。给它补 [n] 会让前端把'代码自己拼出来的那句话'
    # 当引用原文显示在答案下面（17:23 那一屏就是这样：答案和引文逐字相同）。
    # 补标只认文档片段；只剩工具片段时，答案保持无编号。
    chunks = [c for c in chunks if not c.get("synthetic")]
    if not output or not chunks:
        return output, meta

    rebuilt: list[str] = []
    for sentence in split_sentences(output):
        if _CITATION_RE.search(sentence):
            meta["kept"] += 1
            rebuilt.append(sentence)
            continue
        if not looks_factual(sentence):
            # 不构成「可核查事实」的句子默认不补标。但如果它与某片段几乎逐字重合，
            # 说明它就是在复述条款，只是这句话里没有数字/单位让 looks_factual
            # 认出来（例：「特价票（R 舱、O 舱）退改按购票时展示的规则执行」）。
            # 这种句子补标，否则同一段规则会出现前几条带 [1]、最后一条裸着。
            # 只动补标，不写 unsupported：拒答判定仍按原来的事实句口径。
            quoted_index, quoted_score = best_match(sentence, chunks)
            if (
                quoted_index is not None
                and quoted_score >= QUOTE_OVERLAP
                and len(sentence.strip()) >= MIN_CLAIM_LENGTH
            ):
                _debug(
                    "inject [%d] quoted score=%.3f sentence=%r",
                    quoted_index,
                    quoted_score,
                    sentence.strip()[:60],
                )
                rebuilt.append(insert_marker(sentence, quoted_index))
                meta["injected"] += 1
                meta["quoted"] += 1
            else:
                rebuilt.append(sentence)
            continue
        index, score = best_match(sentence, chunks)
        if index is None or score < MIN_OVERLAP:
            _debug(
                "skip sentence=%r best_score=%.3f min=%.2f",
                sentence.strip()[:60],
                score,
                MIN_OVERLAP,
            )
            meta["unsupported"].append(sentence.strip())
            rebuilt.append(sentence)
            continue
        _debug("inject [%d] score=%.3f sentence=%r", index, score, sentence.strip()[:60])
        rebuilt.append(insert_marker(sentence, index))
        meta["injected"] += 1
    return "".join(rebuilt), meta


_SCOPE_TERMS = (
    ("国际航班", "国际航班"),
    ("国际航线", "国际航线"),
    ("国内航班", "国内航班"),
    ("国内航线", "国内航线"),
    ("公务舱", "公务舱"),
    ("头等舱", "头等舱"),
    ("T2航站楼", "T2 航站楼"),
    ("二号航站楼", "T2 航站楼"),
    ("T2", "T2 航站楼"),
    ("日本", "日本"),
    ("延误险", "延误险"),
)

SCOPE_CAVEAT_TMPL = (
    "\n\n注：以上内容引自上传文档，文档未按「{label}」区分适用范围，具体以购票时的规则为准。"
)


# 与 grounding._DOC_BOUNDARY_HINTS 同口径，但这里自带一份：
# citation_guard 不该为了这一句提示反向依赖 grounding。
_BOUNDARY_HINTS = (
    "文档中没有",
    "文档里没有",
    "文档中未提及",
    "未提及",
    "文档未覆盖",
    "文档不包含",
    "不属于文档",
    "文档中涵盖",
    "文档中未涵盖",
    "文档范围",
    "没有能回答",
    "资料中没有",
    "知识库中",
    "没有相关",
)


_BOUNDARY_NEGATIONS = (
    "未区分",
    "不区分",
    "未按",
    "未说明",
    "未包含",
    "未覆盖",
    "未涉及",
    "未提及",
    "未提供",
    "不包含",
    "没有提及",
    "没有",
    "不在",
)


_REDIRECT_HINTS = (
    "另行",
    "需向",
    "建议您查询",
    "建议咨询",
    "建议联系",
    "请咨询",
    "联系客服",
    "未收录",
    "没有收录",
    "未包含",
    "未覆盖",
)


def _declares_boundary(text: str) -> bool:
    """答案有没有自己交代「文档里没有」。

    两种说法都要认：
      - 否定词在前：这些要求不在本航空公司文档中
      - 否定词在后：…仅包含 T1，未包含 T2 航站楼的信息
    所以不能只看一句话里的词序，按「提到文档/知识库/资料 + 出现否定词」组合判。
    """
    compact = "".join(text.split())
    if any(hint in compact for hint in _BOUNDARY_HINTS):
        return True
    # 答案把文档外的部分单独划出去、让用户去别处查（「需另行向…查询」），
    # 或自己说了「未收录/未包含」，边界已经交代清楚——再补一句模板提示只是重复。
    if any(hint in compact for hint in _REDIRECT_HINTS):
        return True
    mentions_doc = any(word in compact for word in ("文档", "知识库", "资料"))
    negated = any(word in compact for word in _BOUNDARY_NEGATIONS)
    return mentions_doc and negated


_OVERREACH_RE = re.compile(
    r"适用于所有|均适用|也不例外|所有(?:航班|航线|舱位|航站楼|客票|旅客类别)"
    # 实测漏网：「国际航班的婴儿票同样适用成人票价 10%」——引用齐全、数字正确，
    # 错在替文档把「按旅客类型写的规则」扩到了「国际航线」。
    r"|同样适用|一律适用|也适用|亦适用|一并适用"
)
# 答案自己已经交代过「这条规则没区分某个维度」时，DIM_GAP 不再补同义注。
_DIM_DECLARED_NEGATIONS = ("未区分", "未说明", "未包含", "未明确", "未提及", "没有写", "不区分")

# 不带限定词也能确定是「扩大维度」的写法：所有舱位、所有航班……
_BARE_SCOPE_RE = re.compile(r"所有(?:舱位|航班|航线|航站楼|旅客|客票)")


def strip_overreach_sentences(output: str) -> tuple[str, list[str]]:
    """删掉「该规则适用于所有航班」这类替文档下的扩大结论。

    只删同时带着限定维度的句子：P2 的「适用于所有经济舱旅客」说明的是舱位内部
    的覆盖范围，不该删。
    """
    if not output or not _OVERREACH_RE.search(output):
        return output, []
    labels = [label for term, label in _SCOPE_TERMS if term in output]
    if not labels:
        return output, []
    kept: list[str] = []
    removed: list[str] = []
    for sentence in split_sentences(output):
        hit = _OVERREACH_RE.search(sentence)
        # 「所有舱位」这种裸维度也要认：实测漏网句只写了「舱位」，不带「公务」。
        narrowed = any(term in sentence for term, _ in _SCOPE_TERMS) or _BARE_SCOPE_RE.search(
            sentence
        )
        if not (hit and narrowed):
            kept.append(sentence)
            continue
        removed.append(sentence.strip())
        # 按逗号切小句，只丢命中的那一截，避免留下「文档未区分舱位，上述规则。」这种残句。
        clauses = [c for c in sentence.split("，") if not _OVERREACH_RE.search(c)]
        rebuilt = "，".join(clauses).strip().rstrip("，,；;")
        if rebuilt and not rebuilt.endswith(("。", "！", "？")):
            rebuilt += "。"
        if len(rebuilt) >= 6:
            kept.append(rebuilt)
    if not removed:
        return output, []
    if not removed:
        return output, []
    rebuilt = "".join(kept).strip()
    return (rebuilt or output), removed


# 文档不会写、但模型爱补的「外部规定」类主题词：
# 宠物去日本补疫苗与检疫、延误险补保额与理赔流程，都是从这里来的。
_OFF_DOC_TOPICS = (
    "疫苗",
    "检疫",
    "隔离",
    "签证",
    "护照",
    "使领馆",
    "大使馆",
    "农林水产省",
    "海关总署",
    "保险公司",
    "理赔",
    "免赔",
    "证券交易所",
    "芯片",
    "寄生虫",
    "狂犬",
    "植入",
    "输入许可",
)

# 建议句不是事实断言，一律放过：删掉「建议提前 3 小时到机场」只会让答案更难用。
_ADVICE_HEAD = re.compile(r"^(建议|请|可以|可|如需|注意|如|若|如果|务必)")
# 列表项本身就在断言事实，剥掉标记后才判断它是不是建议句。
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+•·]|\d+[.、)]|[（(]\d+[)）])\s*")


def _names_absent_topic(sentence: str, chunks: list[dict[str, Any]]) -> str | None:
    """句子里提到的文档外主题词，在片段里一次都没出现过 → 返回该词。

    撞词不等于有出处：「宠物/提前/检疫/许可」都在 pet_transport.txt 里，
    靠它们堆出来的「日本农林水产省输入许可」却是文档里没有的。反过来，
    文档里真有「检疫」时不会误判——判据是「这个词在片段里存不存在」，
    不是「整句像不像」。
    """
    blob = "".join((c.get("content") or "") for c in chunks)
    for topic in _OFF_DOC_TOPICS:
        if topic in sentence and topic not in blob:
            return topic
    return None


_BOUNDARY_AT_HINT = (
    "建议您查询",
    "建议您咨询",
    "建议咨询",
    "建议联系",
    "请咨询",
    "联系客服",
    "请以",
    "仅供参考",
)


def _declares_boundary_strict(text: str) -> bool:
    """宽松版 _declares_boundary 会把陈述句放跑，删句用这一版。

    _declares_boundary 里的「需向 / 另行」是为「需另行向机场查询」这类指路
    准备的，但它同时命中「入境前需向日本…申请检疫许可」——一句纯陈述。
    判据复用错位会让编造句被当成诚实免责保护起来，所以这里只认两件事：
      - 提到文档/以上内容 + 否定词（文档未包含 / 以上内容未覆盖）
      - 明确把用户往外指（建议您查询 / 请咨询 / 请以…为准 / 仅供参考）
    """
    compact = "".join(text.split())
    if any(hint in compact for hint in _BOUNDARY_AT_HINT):
        return True
    # 「以…为准 / 可能不同 / 视…而定」是诚实的收口，不是断言。
    if "为准" in compact:
        return True
    if any(hint in compact for hint in ("可能不同", "可能有所", "视情况", "而定")):
        return True
    mentions_doc = any(
        word in compact for word in ("文档", "知识库", "资料", "以上内容", "以上要求", "以上信息")
    )
    negated = any(word in compact for word in _BOUNDARY_NEGATIONS)
    return mentions_doc and negated


_ORDERED_ITEM_RE = re.compile(r"^(\s*)(\d+)[.、)]\s*")


_DANGLING_LEAD_RE = re.compile(
    r"[^。！？!?\n]*(?:需办理|需提供|需准备|须办理|应办理|要办理|包括|如下)[：:]\s*$"
)
_LIST_START_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.、)])\s*")


def _cut_trailing_promise(line: str) -> str:
    """剪掉行尾那个没兑现的冒号分句，保留同一行里前面已经说完的整句。

    只按句子边界切，不按关键词找：T6 两次实测分别是「通常需办理：」和
    「通常需要：」，词表永远慢模型一步。
    """
    last = 0
    for match in re.finditer(r"[。！？!?]", line):
        last = match.end()
    return line[:last].rstrip()


def _drop_dangling_leads(text: str) -> str:
    """删掉「承诺了内容却给不出来」的引导分句。

    T6 实跑：列表项全被判无出处删掉，只剩「…通常需办理：」一个冒号悬着，
    读起来像答案被截断。这里不动判据，只在排版收尾时剪掉空承诺。
    保守条件：只有当下面既没有列表项、也不是另一个冒号小标题时才剪，
    避免把「规则如下：」+ 一段正经说明这种正常写法误伤。
    """
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if not line.rstrip().endswith(("：", ":")):
            continue
        nxt = next((ln for ln in lines[i + 1 :] if ln.strip()), "")
        # 只看这个冒号后面有没有兑现，不看冒号前面是什么词：
        #   下一行是列表项      → 兑现了，保留
        #   下一行是普通小标题  → 有下级内容，保留
        #   下一行以建议开头    → 许的是条目、给的是建议，剪掉
        #   没有下一行          → 悬空，剪掉
        followed_by_list = bool(_LIST_START_RE.match(nxt))
        followed_by_advice = bool(nxt.strip()) and bool(_ADVICE_HEAD.match(nxt.strip()))
        if not (not nxt.strip() or (followed_by_advice and not followed_by_list)):
            continue
        trimmed = _cut_trailing_promise(line)
        if trimmed != line.rstrip():
            lines[i] = trimmed
    return "\n".join(ln for ln in lines if ln.strip() or True)


def _tidy_after_drop(text: str) -> str:
    """删句后的排版收尾：有序列表重编号 + 压缩空行。

    删掉「2. 日本入境要求」整条后，原答案会变成 1. … 3. …，空格也留在原处，
    读起来像答案坏了。只修排版，不改字。
    """
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = _drop_dangling_leads(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = text.split("\n")
    counters: dict[str, int] = {}
    prev_indent: str | None = None
    for i, line in enumerate(lines):
        match = _ORDERED_ITEM_RE.match(line)
        if not match:
            if line.strip():
                prev_indent = None
            continue
        indent = match.group(1)
        counters[indent] = counters.get(indent, 0) + 1 if prev_indent == indent else 1
        lines[i] = f"{indent}{counters[indent]}. " + line[match.end() :]
        prev_indent = indent
    return "\n".join(lines)


_STRICT_UNITS = ("公斤", "厘米", "小时", "分钟", "周岁", "毫升", "Wh", "ml")


def _strict_factual(text: str) -> bool:
    """判「该不该删」用的严格版事实句判定。

    全局的 looks_factual 靠 _UNITS 认单位，那张表里有「楼 号 点 次 天」——
    补标时宽松没问题（宁可多补一个编号），但拿来判「这句没出处就删掉」就过线了：
    「其他航站楼…以购票时的规定为准」就是被「楼」判成事实句删掉的。
    """
    if re.search(r"\d", text):
        return True
    if re.search(r"[A-Z]{1,3}\d", text):
        return True
    if re.search(r"(?<![A-Za-z])[A-Z]{2,}(?![a-z])", text):
        return True
    return any(unit in text for unit in _STRICT_UNITS)


def _names_document(text: str, chunks: list[dict[str, Any]]) -> bool:
    """句子自带文档名就算有出处：正文写「具体规则来自《xxx.txt》」与写 [1] 等效。"""
    if "《" in text and "》" in text:
        return True
    return any((c.get("filename") or "") and (c.get("filename") or "") in text for c in chunks)


# --- 出口清洗：模型把工具调用当正文吐出来 -------------------------------------
# 有些模型/网关不把函数调用放进 tool_calls，而是把 <tool_call>{"name": ...}</tool_call>
# 直接写进正文。这段文本对读者没有意义，而且会顶掉紧随其后的真实答案：
# 它内部没有句号，split_sentences 会在逗号或大括号处切开，前半截"没编号也没出处"
# 被当作离题句删掉，后半截（"}" / "）" / "</tool_call>"）就悬在答案开头。
# 所以要在入口先清掉，而不是指望下游的切句器认识 JSON。
_TOOL_BLOCK_RE = re.compile(r"<tool_call>.*?</tool_call>", re.IGNORECASE | re.DOTALL)
_TOOL_OPEN_TO_END_RE = re.compile(r"<tool_call>.*\Z", re.IGNORECASE | re.DOTALL)
_TOOL_TAG_RE = re.compile(
    r"</?tool_call>|<\|tool_call\|>|</?function_call>|<\|function_call\|>",
    re.IGNORECASE,
)
_JSON_LINE_RE = re.compile(
    r'^\s*[\{\[]\s*"(?:name|arguments|parameters|tool_call_id)"\s*:',
    re.MULTILINE,
)
# 删完东西以后，开头残留的收尾符号（"}" "）" 之类）要一起收掉。
_DANGLING_PREFIX = "）)]}】》>,，、；;：:"


def _drop_json_blobs(text: str) -> tuple[str, int]:
    """删掉正文里成段出现的 JSON 对象（只认带 arguments/parameters 这种工具键的）。"""
    out: list[str] = []
    removed = 0
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "{":
            depth = 0
            j = i
            while j < n:
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j < n:
                blob = text[i : j + 1]
                if (
                    '"arguments"' in blob
                    or '"parameters"' in blob
                    or '"tool_call_id"' in blob
                ):
                    removed += 1
                    i = j + 1
                    continue
        out.append(text[i])
        i += 1
    return "".join(out), removed


def _strip_dangling_prefix(output: str) -> str:
    """删句/删块之后，开头孤立的收尾符号要一起收掉。"""
    text = output.lstrip()
    while text and text[0] in _DANGLING_PREFIX:
        text = text[1:].lstrip()
    return text


def strip_tool_markup(output: str) -> tuple[str, int]:
    """清掉正文里的工具调用残留。返回 (清洗后文本, 删掉的块数)。"""
    if not output:
        return output, 0
    removed = 0
    text, n = _TOOL_BLOCK_RE.subn("", output)
    removed += n
    text, n = _TOOL_OPEN_TO_END_RE.subn("", text)
    removed += n
    text, n = _TOOL_TAG_RE.subn("", text)
    removed += n
    text, n = _drop_json_blobs(text)
    removed += n
    kept_lines = [
        line for line in text.splitlines() if not _JSON_LINE_RE.match(line)
    ]
    if len(kept_lines) != len(text.splitlines()):
        removed += len(text.splitlines()) - len(kept_lines)
    text = "\n".join(kept_lines)
    text = _strip_dangling_prefix(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), removed


def strip_offdoc_sentences(
    output: str,
    chunks: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    """删掉「整篇有引用、但这一句既没编号也没出处」的断言句。

    只处理带硬事实的句子（数字/单位/航班号）和文档外主题词句；建议句放过。
    覆盖不到软性编造（「部分航司另有规定」）与「有编号但引错片段」，见
    docs/fabrication_cases.md 第五节。
    """
    if not output or not output.strip() or not chunks:
        return output, []
    kept: list[str] = []
    dropped: list[str] = []
    for sentence in split_sentences(output):
        stripped = sentence.strip()
        if _CITATION_RE.search(sentence) or len(stripped) < MIN_CLAIM_LENGTH:
            kept.append(sentence)
            continue
        payload = _LIST_MARKER_RE.sub("", stripped)
        if len(payload) < MIN_CLAIM_LENGTH:
            kept.append(sentence)
            continue
        # 正文自带文档名，等于带了出处。
        if _names_document(payload, chunks):
            kept.append(sentence)
            continue
        if _ADVICE_HEAD.match(payload):
            kept.append(sentence)
            continue
        # 自己交代过边界的句子是诚实的免责，删掉它会让答案更像在编。
        # 这里用严格版：宽松版会把「需向日本…申请」这种陈述当免责放跑。
        if _declares_boundary_strict(payload):
            kept.append(sentence)
            continue
        absent = _names_absent_topic(payload, chunks)
        if absent:
            dropped.append(f"{stripped}  [文档无:{absent}]")
            continue
        _, score = best_match(sentence, chunks)
        # 接近逐字复述的裸句算有出处，不删。
        if score >= STRICT_ANCHOR:
            kept.append(sentence)
            continue
        # 以冒号结尾的列表项是分类标题（「3. **航空公司规定**：」），
        # 它下面还挂着子项。删掉会让子项挂到上一项下面，结构错位。
        if payload.rstrip(" *：:").rstrip().endswith(("：", ":")) or payload.rstrip(" *").endswith(
            ("：", ":")
        ):
            kept.append(sentence)
            continue
        # 列表项剥掉标记后就是一句断言：没编号、又没接近逐字复述，删。
        if _LIST_MARKER_RE.match(stripped):
            dropped.append(f"{stripped}  [列表项无出处]")
            continue
        if _strict_factual(payload):
            dropped.append(stripped)
            continue
        kept.append(sentence)
    # 一句都没删也要走排版收尾：T6 实测「…需办理：」本身没被任何判据删掉，
    # dropped 为空就直接 return，悬空冒号原样留在答案里。
    if not dropped:
        return _strip_dangling_prefix(_tidy_after_drop(output)).strip(), []
    rebuilt = _strip_dangling_prefix(_tidy_after_drop("".join(kept).strip()))
    return (rebuilt or output), dropped


# 问题里可能出现的维度词。长的放前面，命中后不再看被它包含的短词。
_DIMENSION_TERMS = (
    "超级经济舱",
    "国际航班",
    "国内航班",
    "国际航线",
    "国内航线",
    "国际线",
    "国内线",
    "经济舱",
    "公务舱",
    "头等舱",
    "航站楼",
    "T1",
    "T2",
    "T3",
    "T4",
    "国际",
    "国内",
    "单程",
    "往返",
)
# 问题问的「属性」——决定要在这个维度下找什么，而不是只看维度词在不在。
# 只用可比对的名词性属性。疑问词（几点 / 多久 / 多少钱 / 几楼）不是属性：
# 片段里不会写「几点」，拿它去比永远找不到共现，会把每个问题都判成缺口。
_ATTRIBUTE_WORDS = (
    "开放",
    "关闭",
    "开始",
    "截止",
    "结束",
    "时间",
    "时长",
    "费用",
    "手续费",
    "收费",
    "价格",
    "额度",
    "限额",
    "公斤",
    "岁",
    "楼层",
    "位置",
)

DIM_GAP_TMPL = "\n\n注：上传文档提到了「{dim}」，但没有写「{attr}」方面的规定；上面相关说法请以航空公司公告为准。"


def _question_dimensions(question: str) -> list[str]:
    """按长词优先取维度，命中长词后跳过被它包含的短词。"""
    picked: list[str] = []
    for term in _DIMENSION_TERMS:
        if term not in question:
            continue
        if any(term in other or other in term for other in picked):
            continue
        picked.append(term)
    return picked


def dimension_gap(question: str, chunks: list[dict[str, Any]]) -> tuple[str, str] | None:
    """问题问的「维度 × 属性」，文档有没有在同一个句子里给出来。"""
    question = (question or "").strip()
    if not question or not chunks:
        return None
    dims = _question_dimensions(question)
    attrs = [w for w in _ATTRIBUTE_WORDS if w in question]
    if not dims or not attrs:
        return None

    sentences: list[str] = []
    for chunk in chunks:
        sentences.extend(split_sentences(chunk.get("content") or ""))
    blob = "".join(sentences)

    for dim in dims:
        # 文档根本没谈这一维：属于「未区分维度」，交给 append_scope_caveat。
        if dim not in blob:
            continue
        for attr in attrs:
            covered = any(dim in sentence and attr in sentence for sentence in sentences)
            if not covered:
                return dim, attr
    return None


def append_dimension_gap_caveat(
    output: str,
    question: str,
    chunks: list[dict[str, Any]],
) -> tuple[str, str | None]:
    """文档缺「某维度下的所问属性」时补一句提示，不动答案内容。"""
    gap = dimension_gap(question, chunks)
    if not gap:
        return output, None
    dim, attr = gap
    if "上传文档提到了" in (output or ""):
        return output, None
    # 答案里已经写了「文档未区分/未说明 + 该维度」，不再补一句同义的注。
    for sentence in split_sentences(output or ""):
        if dim in sentence and any(word in sentence for word in _DIM_DECLARED_NEGATIONS):
            return output, None
    return (output or "").rstrip() + DIM_GAP_TMPL.format(dim=dim, attr=attr), f"{dim}/{attr}"


def _last_user_text(messages: Iterable[Any]) -> str:
    """取最后一条用户消息：维度要拿问题判，不能从答案里反推。"""
    for message in reversed(list(messages)):
        if getattr(message, "type", None) in ("human", "user"):
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def append_scope_caveat(
    output: str,
    chunks: list[dict[str, Any]],
) -> tuple[str, str | None]:
    """文档只按 A 维写、答案却把它套到 B 维时，补一句范围提示。

    只认一个方向：限定词出现在答案里、却不在它引用的片段里。
    找不到引用时退回全部片段比对，仍找不到才加，避免漏判成不提示。
    """
    if not output or not output.strip() or not chunks:
        return output, None
    # 先删「适用于所有航班」式断言：它比漏提示更糟——带编号、读者会当成原文。
    output, _ = strip_overreach_sentences(output)
    if "文档未按" in output or _declares_boundary(output):
        return output, None

    cited = {int(token.strip("[]")) for token in _CITATION_RE.findall(output)}
    pool = "".join(
        str(chunk.get("content") or "")
        for chunk in chunks
        if not cited or int(chunk.get("index", 0)) in cited
    )
    if not pool:
        pool = "".join(str(chunk.get("content") or "") for chunk in chunks)

    for term, label in _SCOPE_TERMS:
        if term in output and term not in pool:
            # 答案已经点明「未区分/未说明 + 这个维度」时不再补同义的尾注（T2 复读）。
            # 这句自述常常不带「文档」二字，_declares_boundary 认不出，只能按维度词判。
            for sentence in split_sentences(output):
                if term in sentence and any(w in sentence for w in _DIM_DECLARED_NEGATIONS):
                    return output, None
            return output.rstrip() + SCOPE_CAVEAT_TMPL.format(label=label), label
    return output, None


def guard_answer(
    output: str,
    messages: Iterable[Any],
    allow_refusal: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Entry point used by the agent run loop.

    Returns the corrected text plus a metadata dict for logging and tests. With
    ``allow_refusal=False`` (the default) the text is only ever enriched with
    markers, never replaced — refusing here would also refuse questions the
    documents do cover, whenever the model chose not to search.
    """
    messages = list(messages)
    # 先把正文里的工具调用残留清掉：它没有句号，后面的切句器处理不了。
    output, _markup_removed = strip_tool_markup(output)
    chunks = extract_chunks(messages)
    meta: dict[str, Any] = {
        "chunks": len(chunks),
        "best_distance": best_distance(chunks),
        "relevant": has_relevant_chunks(chunks),
        "refused": False,
        "injected": 0,
        "unsupported": [],
        "kept": 0,
        "simulated_flight": any(bool(c.get("simulated")) for c in chunks),
        "stripped_tool_markup": _markup_removed,
        # 只有工具片段、没有文档片段：这一轮的数字来自工具，不是编造。
        # 编号按设计永远不出现（16.28），所以不能按"无引用事实"拒答。
        "tool_only_evidence": bool(chunks)
        and not any(not c.get("synthetic") for c in chunks),
        # 编号 -> 文件名 + 片段正文：前端据此把 [n] 渲染成可点，
        # 查不到映射就保持纯文本，不允许前端自己推算编号对应的文档。
        "citations": [
            {
                "index": c["index"],
                "filename": c["filename"],
                "content": (c["content"] or "")[:300],
            }
            for c in chunks
            if not c.get("synthetic")
        ],
    }

    _debug("chunks=%d best_distance=%s", len(chunks), meta["best_distance"])

    if (
        allow_refusal
        and not meta["relevant"]
        and output.strip()
        and not is_refusal(output)
        and any(looks_factual(sentence) for sentence in split_sentences(output))
    ):
        meta["refused"] = True
        return REFUSAL_TEXT, meta

    if not chunks:
        # Nothing was retrieved, so there is no source to point at. Report the
        # bare factual sentences instead of inventing a marker.
        _debug("no chunks retrieved; %d bare factual sentence(s)", len(meta["unsupported"]))
        meta["unsupported"] = [
            sentence.strip()
            for sentence in split_sentences(output)
            if looks_factual(sentence) and not _CITATION_RE.search(sentence)
        ]
        return output, meta

    # Chunks exist: attribution is decided per sentence by overlap, not by the
    # retrieval distance threshold, which is too coarse at sentence level.
    corrected, citation_meta = enforce_citations(output, chunks)
    meta.update(citation_meta)

    # 检索确实发生了，但答案里没有一句含事实的话能锚到这 5 个片段上：
    # 这说明模型拿常识顶了上来（检索到的是无关文档也算这一种）。
    # 这句判断不看距离、只看词重叠，所以对「不问也答」和「查了不用」同样拦得住。
    if meta["injected"] == 0 and meta["kept"] == 0 and meta["unsupported"]:
        logger.warning(
            "citation_guard: retrieved %d chunk(s) but %d factual sentence(s) anchored to none; refusing",
            len(chunks),
            len(meta["unsupported"]),
        )
        meta["refused"] = True
        meta["reason"] = "ungrounded"
        return REFUSAL_TEXT, meta

    # 检索发生了，但整篇答案没有任何一句能对上片段：说明内容不是来自文档。
    # 这条不看措辞、不看是否含数字事实，专门拦「客套话式推脱」——
    # 上一轮的 "股票代码取决于具体航空公司……我无法提供确切的股票代码" 就是靠这条拦。
    if not meta["refused"]:
        overlap = max_sentence_overlap(output, chunks)
        meta["max_overlap"] = overlap
        if overlap < MIN_OVERLAP:
            logger.warning(
                "citation_guard: retrieved %d chunk(s) but whole answer max overlap %.4f < %.2f; refusing",
                len(chunks),
                overlap,
                MIN_OVERLAP,
            )
            meta["refused"] = True
            meta["reason"] = "no_overlap"
            return REFUSAL_TEXT, meta

    # 范围越界不是编造：数字可能有出处，错在替文档补了一个它没写的适用范围。
    # 这类错误 citation_miss_ids 看不见（有引用、也不拒答），只能靠这一句提示。
    # 句级审核：整篇有引用时的漏网编造。删句比整篇拒答更合适——
    # 一篇答案里可能九成有出处，拒掉整篇会把有用信息一起扔掉。
    corrected, dropped = strip_offdoc_sentences(corrected, chunks)
    if dropped:
        meta["dropped_sentences"] = dropped
        logger.warning(
            "citation_guard: dropped %d off-doc sentence(s) %r",
            len(dropped),
            [s[:40] for s in dropped],
        )

    corrected, scope_label = append_scope_caveat(corrected, chunks)
    if scope_label:
        meta["scope_caveat"] = scope_label
        logger.warning("citation_guard: scope caveat appended (%s)", scope_label)

    # 第二条路：限定词就在片段里，缺的是「该维度下的所问属性」（T3）。
    # 上一条按答案里的限定词判，判不到这种；这条按问题里的维度 + 属性判。
    if not scope_label:
        corrected, gap_label = append_dimension_gap_caveat(
            corrected, _last_user_text(messages), chunks
        )
        if gap_label:
            meta["dimension_gap"] = gap_label
            logger.warning("citation_guard: dimension gap caveat appended (%s)", gap_label)

    # 模拟数据必须被说出来，而且不能靠提示词：这一轮已经是"提示词要求了、模型没照做"
    # 的第二个样例。声明放在最前面——用户读到的第一句就该知道这班不是真的。
    if (
        meta.get("simulated_flight")
        and not looks_like_refusal(corrected)
        and not _DISCLOSURE_RE.search(corrected)
    ):
        corrected = SIMULATED_DISCLOSURE + "\n\n" + corrected
        meta["disclosure_added"] = True
        logger.warning("citation_guard: simulated flight data, disclosure prepended")

    # 一条可指的来源都没有时，正文里的 [n] 和 "[n] ..." 脚注行都指不到东西：
    # 前端渲染不出引文，读者看到的就是一个悬空编号挂一行抄来的英文。
    if not meta["citations"]:
        cleaned = drop_orphan_citations(corrected)
        if cleaned != corrected:
            meta["dropped_orphan_citations"] = True
            logger.warning("citation_guard: dropped orphan citation markers")
            corrected = cleaned

    return corrected, meta


_REFUSAL_HEAD = re.compile(
    r"(文档|知识库)[^。！？\n]{0,10}(没有|未提及|未涉及|不包含|未收录|未提供)"
    r"|没有能回答这个问题|不属于上传文档"
)


def looks_like_refusal(text: str) -> bool:
    """只看首句是不是拒答口吻。整篇扫关键词会误伤正常答案。"""
    if not text or not text.strip():
        return False
    head = re.split(r"[。！？\n]", text.strip(), maxsplit=1)[0]
    return bool(_REFUSAL_HEAD.search(head))


_FOOTNOTE_LINE_RE = re.compile(r"^\s*\[\d+\]\s*\S")


def drop_orphan_citations(text: str) -> str:
    """删掉指向不存在编号的东西：整行脚注（"[1] xxx"）+ 正文里的 [n]。

    只在 `citations` 为空时调用。有来源的答案不能走这条路——那里的编号能对上文档。
    """
    if not text:
        return text
    kept = [line for line in text.splitlines() if not _FOOTNOTE_LINE_RE.match(line)]
    cleaned = "\n".join(kept)
    return strip_citations(cleaned)


def strip_citations(text: str) -> str:
    """拒答不该带引用编号：编号指向单篇文档，支撑不了"全部文档都没有"的结论。"""
    if not text:
        return text
    cleaned = re.sub(r"\[\d+\]", "", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text or "")
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def max_sentence_overlap(text: str, chunks: list[dict[str, Any]]) -> float:
    """逐句与片段比对，取全篇最高重叠分。

    与逐句补标用的是同一套字符二元组口径，区别只在于这里对「所有句子」都算，
    不限于含数字的事实句——客套话和反问式推脱正是从那个缝里漏过去的。
    """
    best = 0.0
    sources = [_bigrams(chunk.get("content") or "") for chunk in chunks]
    for sentence in split_sentences(text):
        target = _bigrams(sentence)
        if not target:
            continue
        for source in sources:
            if not source:
                continue
            score = len(target & source) / len(target)
            if score > best:
                best = score
    return best

# ruff-clean-1
