"""citation_guard 的回归测试：补标、无据拒答、整篇无锚定、拒答清编号。

不依赖数据库与模型，只构造假的 ToolMessage 载荷。
"""

import json

from app.agents.citation_guard import (
    MIN_OVERLAP,
    REFUSAL_TEXT,
    enforce_citations,
    extract_chunks,
    guard_answer,
    has_relevant_chunks,
    has_uncited_concrete_facts,
    looks_factual,
    looks_like_refusal,
    max_sentence_overlap,
    parse_tool_payload,
    strip_citations,
)

CHANGE_REFUND = (
    "起飞前 4 小时（含）以外办理改签，可免费改签一次；起飞前 4 小时以内办理改签，"
    "收取票面价 10% 的手续费。退票在航班起飞前 24 小时以外收取票面价 5% 的手续费。"
)
CHECKIN = (
    "国内航班值机柜台在航班起飞前 45 分钟关闭，网上值机在航班起飞前 36 小时开放，"
    "登机口在航班起飞前 20 分钟关闭，请提前到达 T1 航站楼。"
)
MU_TEXT = (
    "MU5121 航班由上海浦东（PVG）飞往北京首都（PEK），计划起飞时间 08:30，"
    "登机口 B12，位于浦东机场 T1 航站楼 B 指廊，安检后步行约 8 分钟。"
    "登机口在起飞前 20 分钟（08:10）关闭。"
)
BAGGAGE = (
    "经济舱旅客免费托运额度为 20 公斤，单件托运行李重量不得超过 32 公斤，"
    "随身行李尺寸不超过 20×40×55 厘米且重量不超过 10 公斤。"
)


class FakeToolMessage:
    """只带 citation_guard 真正读取的两个属性。"""

    type = "tool"
    name = "search_documents"

    def __init__(self, content):
        self.content = content


def payload(items):
    return {"results": items}


def chunk(text, filename, distance):
    return {"content": text, "filename": filename, "distance": distance}


def json_msg(text=CHANGE_REFUND, filename="change_refund.txt", distance=0.31):
    return FakeToolMessage(
        json.dumps(payload([chunk(text, filename, distance)]), ensure_ascii=False)
    )


def str_msg(text=CHECKIN, filename="checkin_rules.txt", distance=0.42):
    return FakeToolMessage(str(payload([chunk(text, filename, distance)])))


def dict_msg(text=CHECKIN, filename="checkin_rules.txt", distance=0.42):
    return FakeToolMessage(payload([chunk(text, filename, distance)]))


# --- 载荷解析 -------------------------------------------------------------


def test_parse_tool_payload_accepts_three_shapes():
    assert parse_tool_payload(json_msg().content) is not None
    assert parse_tool_payload(str_msg().content) is not None
    assert parse_tool_payload(dict_msg().content) is not None


def test_extract_chunks_counts_and_dedups():
    assert len(extract_chunks([json_msg(), str_msg()])) == 2
    # 同一条内容以 str(dict) 与 dict 两种形态出现，只算一段
    assert len(extract_chunks([str_msg(), dict_msg()])) == 1


# --- 引用补标 -------------------------------------------------------------


def test_missing_marker_is_injected_and_existing_kept():
    answer = (
        "起飞前 4 小时以外改签免费，不限次数。[1]\n\n"
        "起飞前 4 小时以内改签要收取票面价 10% 的手续费。"
    )
    corrected, meta = guard_answer(answer, [json_msg()])
    assert meta["injected"] == 1
    assert corrected.count("[1]") == 2
    assert meta["unsupported"] == []


def test_marker_lands_before_period():
    corrected, meta = guard_answer("国内航班值机柜台在航班起飞前 45 分钟关闭。", [str_msg()])
    assert meta["injected"] == 1
    assert corrected == "国内航班值机柜台在航班起飞前 45 分钟关闭[1]。"


def test_far_distance_still_injects():
    """距离不再当归属判据：0.58 仍补标，只是 relevant 为 False。"""
    corrected, meta = guard_answer(
        "国内航班值机柜台在航班起飞前 45 分钟关闭。", [str_msg(distance=0.58)]
    )
    assert meta["injected"] == 1
    assert corrected.endswith("关闭[1]。")
    assert meta["relevant"] is False


def test_enforce_citations_direct():
    baggage_msg = FakeToolMessage(
        json.dumps(payload([chunk(BAGGAGE, "baggage_allowance.txt", 0.35)]), ensure_ascii=False)
    )
    corrected, meta = enforce_citations("单件行李不得超过 32 公斤。", extract_chunks([baggage_msg]))
    assert "[1]" in corrected
    assert meta["injected"] == 1


# --- 没检索时的行为 -------------------------------------------------------


def test_no_chunks_never_injects_and_never_refuses_by_default():
    stock = (
        "我们公司的股票代码是 MU（中国东方航空股份有限公司）。这是通用航空知识，不在上传的文档中。"
    )
    kept, meta = guard_answer(stock, [])
    assert kept == stock
    assert meta["injected"] == 0
    assert meta["refused"] is False


def test_allow_refusal_refuses_factual_answer_without_evidence():
    refused, meta = guard_answer("我们公司的股票代码是 MU。", [], allow_refusal=True)
    assert meta["refused"] is True
    assert refused == REFUSAL_TEXT


def test_greeting_is_not_refused():
    greeting = "你好！我是航空客服助手，可以帮你查询航班、行李和改签政策。"
    kept, meta = guard_answer(greeting, [], allow_refusal=True)
    assert meta["refused"] is False
    assert kept == greeting


def test_refusal_text_is_not_rewritten_twice():
    kept, meta = guard_answer(REFUSAL_TEXT, [], allow_refusal=True)
    assert kept == REFUSAL_TEXT
    assert meta["refused"] is False


# --- 检索了但与片段无关 ---------------------------------------------------


def test_orphan_fact_is_refused():
    kept, meta = guard_answer("宠物运费为每公斤 20 元。", [json_msg()])
    assert kept == REFUSAL_TEXT
    assert meta["refused"] is True
    assert len(meta["unsupported"]) == 1


def test_irrelevant_chunk_plus_fabrication_is_refused():
    kept, meta = guard_answer(
        "我们航空公司的股票代码是 MU（中国东方航空股份有限公司）。",
        [str_msg(distance=0.62)],
    )
    assert kept == REFUSAL_TEXT
    assert meta["refused"] is True


def test_self_cited_answer_is_kept():
    answer = "值机柜台在起飞前 45 分钟关闭[1]。"
    kept, meta = guard_answer(answer, [str_msg(distance=0.62)])
    assert kept == answer
    assert meta["refused"] is False


# --- 整篇无锚定（本轮新增规则）--------------------------------------------


def test_ambiguous_dodge_is_refused_by_overlap():
    """不含任何事实句的推脱：unsupported 为空，只能靠整篇重叠规则拦住。"""
    dodge = (
        "股票代码取决于具体航空公司。由于您没有说明是哪家航空公司，我无法提供确切的股票代码。"
        "如果您能提供航空公司的名称或更多信息，我可以帮您查找相关文档中的信息。"
    )
    kept, meta = guard_answer(dodge, [json_msg(), str_msg()])
    assert kept == REFUSAL_TEXT
    assert meta["refused"] is True
    assert meta["reason"] == "no_overlap"
    assert meta["max_overlap"] < MIN_OVERLAP


def test_short_dodge_is_refused():
    kept, meta = guard_answer("请提供航空公司名称，我再帮您查。", [json_msg()])
    assert kept == REFUSAL_TEXT
    assert meta["reason"] == "no_overlap"


def test_paraphrased_answer_is_not_refused():
    """同义改写的正常答案必须放行，这是阈值不能抬高的原因。"""
    answer = "这趟航班在浦东一号航站楼登机，从安检口走到 B 指廊大概要八分钟。"
    mu = FakeToolMessage(
        json.dumps(
            payload(
                [
                    chunk(
                        MU_TEXT,
                        "flight_mu5121.txt",
                        0.42,
                    )
                ]
            ),
            ensure_ascii=False,
        )
    )
    kept, meta = guard_answer(answer, [mu])
    assert meta["max_overlap"] >= MIN_OVERLAP
    assert meta["refused"] is False
    # 同义改写句可能被补标，判的是「不拒答」，不是「一字不改」
    assert kept.replace("[1]", "") == answer


def test_max_sentence_overlap_separates_the_two_classes():
    mu = [
        {
            "index": 1,
            "filename": "f.txt",
            "content": (
                "MU5121 航班由上海浦东（PVG）飞往北京首都（PEK），计划起飞时间 08:30，"
                "登机口 B12，位于浦东机场 T1 航站楼 B 指廊，安检后步行约 8 分钟。"
            ),
        }
    ]
    dodge = "股票代码取决于具体航空公司。由于您没有说明是哪家航空公司，我无法提供确切的股票代码。"
    faithful = "MU5121 的登机口是 B12，位于浦东机场 T1 航站楼 B 指廊，安检后步行约 8 分钟。"
    assert max_sentence_overlap(dodge, mu) < MIN_OVERLAP
    assert max_sentence_overlap(faithful, mu) > 0.5


# --- 相关性、句子判定、拒答识别 -------------------------------------------


def test_has_relevant_chunks_threshold():
    assert has_relevant_chunks([{"index": 1, "filename": "a", "content": "x", "distance": 0.31}])
    assert not has_relevant_chunks(
        [{"index": 1, "filename": "a", "content": "x", "distance": 0.65}]
    )
    assert not has_relevant_chunks([])


def test_looks_factual():
    assert looks_factual("单件行李不得超过 32 公斤。")
    assert not looks_factual("另外，请注意时间安排。")
    assert looks_factual("MU5121 的登机口是 B12。")


def test_looks_like_refusal_only_reads_first_sentence():
    assert looks_like_refusal(REFUSAL_TEXT)
    assert looks_like_refusal("上传的文档中没有关于股票代码的信息。")
    assert not looks_like_refusal("MU5121 的登机口是 B12。文档中没有其他航班信息。")


def test_meta_citations_carry_content_for_click_through():
    """前端要把 [n] 做成可点，meta["citations"] 必须带 index/filename/content。"""
    text, meta = guard_answer(
        "单件行李不得超过 32 公斤。",
        [json_msg(BAGGAGE, "baggage_allowance.txt", 0.35)],
    )
    assert "[1]" in text
    cites = meta["citations"]
    assert len(cites) == 1
    assert cites[0]["index"] == 1
    assert cites[0]["filename"] == "baggage_allowance.txt"
    assert cites[0]["content"].startswith("经济舱旅客免费托运额度为 20 公斤")


def test_strip_citations():
    assert strip_citations("文档中没有股票代码[1][2]。") == "文档中没有股票代码。"
    assert strip_citations("没有相关信息") == "没有相关信息"


def test_uncited_concrete_facts_are_detected():
    """编造裸编号：三位以上数字或独立两位字母，且没有任何 [n]。"""
    assert has_uncited_concrete_facts("我们公司的股票代码是 MU， A 股代码 600115。")
    assert has_uncited_concrete_facts("A 股代码为 600115。")
    # 时间不在此列：08:30 被冒号切成两段两位数字，不该触发这条闸门
    assert not has_uncited_concrete_facts("该航班 08:30 起飞。")


def test_cited_concrete_facts_are_not_flagged():
    assert not has_uncited_concrete_facts("我们公司的股票代码是 600115[1]。")
    assert not has_uncited_concrete_facts("该航班 08:30 起飞[2]。")


def test_plain_text_without_codes_is_not_flagged():
    assert not has_uncited_concrete_facts(REFUSAL_TEXT)
    assert not has_uncited_concrete_facts("你好！我可以帮你查航班、行李和改签政策。")


# --- 逐字复述的条款句 ------------------------------------------------------

SPECIAL_FARE = (
    "客票改签\n起飞前 4 小时（含）以外：免费改签一次，仅限同航线同日舱位。\n"
    "起飞前 4 小时以内：收取票面价 10% 的改签费。\n\n客票退票\n"
    "特价票（R 舱、O 舱）退改按购票时展示的规则执行，通常不退不改。"
)
SPECIAL_FARE_CLAUSE = "特价票（R 舱、O 舱）退改按购票时展示的规则执行，通常不退不改。"


def test_quoted_clause_without_numbers_gets_marker():
    """句子没有数字/单位，但与片段几乎逐字重合，应按复述补标。"""
    text, meta = guard_answer(
        SPECIAL_FARE_CLAUSE,
        [json_msg(SPECIAL_FARE, "change_refund.txt", 0.31)],
    )
    assert "[1]" in text
    assert meta["quoted"] == 1


def test_plain_sentence_is_not_forced_to_cite():
    """寒暄/过渡句与片段不重合，不能被硬塞编号。"""
    text, meta = guard_answer(
        "不客气！如果还有其他问题，随时可以问我。",
        [json_msg(SPECIAL_FARE, "change_refund.txt", 0.31)],
    )
    assert "[1]" not in text
    assert meta["quoted"] == 0


# --- 范围越界提示 ----------------------------------------------------------

INTL_ASK = "国际航班经济舱可以免费托运多少公斤。"
BAGGAGE_TEXT = "免费托运行李额度（按舱位）\n经济舱：20 公斤，1 件\n公务舱：30 公斤，2 件"


def test_scope_caveat_appended_when_cited_chunk_lacks_scope():
    """答案把「按舱位」答成「国际航班」，引用的片段里没有「国际」→ 加提示。"""
    text, meta = guard_answer(
        "国际航班经济舱可以免费托运 20 公斤，1 件[1]。",
        [json_msg(BAGGAGE_TEXT, "baggage_allowance.txt", 0.30)],
    )
    assert "文档未按「国际航班」区分适用范围" in text
    assert meta["scope_caveat"] == "国际航班"


def test_no_scope_caveat_when_chunk_mentions_the_scope():
    """片段本来就写了国际航班 → 不算越界，不加提示。"""
    text, meta = guard_answer(
        "国际航班柜台关闭时间为起飞前 60 分钟[1]。",
        [json_msg("值机时间\n国际航班柜台关闭：起飞前 60 分钟。", "checkin_rules.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


def test_no_scope_caveat_when_answer_declares_boundary():
    """已经声明文档没有的部分（T6/T7 那种），不该再补一句提示。"""
    text, meta = guard_answer(
        "文档中只提及浦东 T1 的休息室，T2 的信息文档中没有[1]。",
        [json_msg("休息室\n浦东 T1 国内出发 3 楼。", "lounge_access.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


def test_boundary_declared_with_negation_before_doc():
    """「不在本航空公司文档中」也算声明边界，不该再补范围提示。"""
    text, meta = guard_answer(
        "日本入境检疫要求不在本航空公司文档中，需向日本检疫机构确认。",
        [json_msg(BAGGAGE_TEXT, "baggage_allowance.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


def test_boundary_declared_with_negation_after_listing():
    """「仅包含 T1…，未包含 T2…」也算声明边界。"""
    text, meta = guard_answer(
        "根据上传的文档，目前仅有浦东 T1 的休息室信息，未包含 T2 航站楼的楼层信息[1]。",
        [json_msg("休息室\n浦东 T1 国内出发 3 楼。", "lounge_access.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


def test_no_caveat_when_answer_points_to_external_check():
    """答案把文档外部分划出去让用户另行查询，不再补模板提示。"""
    text, meta = guard_answer(
        "上述为航司宠物托运规定，日本入境检疫要求需另行向日本农林水产省查询。",
        [json_msg("宠物运输\n需使用航空箱，每航班最多 2 只。", "pet_transport.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


def test_no_caveat_when_answer_states_the_dimension_itself():
    """模型自己写了「文档未区分国内与国际航线」，出口不再叠模板。"""
    text, meta = guard_answer(
        "文档按舱位给的额度：经济舱 20 公斤、1 件[1]。文档未区分国内与国际航线，国际线以票面规则为准。",
        [json_msg(BAGGAGE_TEXT, "baggage_allowance.txt", 0.30)],
    )
    assert "文档未按" not in text
    assert "scope_caveat" not in meta


CHANGE_TEXT = "改签手续费（按时间）：起飞前 4 小时以内收取票面价 10% 的改签费"
CARRYON_TEXT = "随身行李（按舱位）：经济舱 1 件，不超过 7 公斤，尺寸 55×40×20 厘米"


def test_overreach_sentence_removed():
    """「这些规则适用于所有舱位」是模型推论，删掉。"""
    text, _ = guard_answer(
        "公务舱改签规则如下：起飞前 4 小时以内收取 10%[1]。\n\n这些规则适用于所有舱位，公务舱也不例外[1]。",
        [json_msg(CHANGE_TEXT, "change_refund.txt", 0.30)],
    )
    assert "适用于所有舱位" not in text
    assert "10%" in text


def test_overreach_kept_for_cabin_internal_scope():
    """「适用于所有经济舱旅客」讲的是舱位内部，不删。"""
    text, _ = guard_answer(
        "经济舱随身行李 1 件、7 公斤、55×40×20 厘米[1]。这是按舱位规定的标准，适用于所有经济舱旅客。",
        [json_msg(CARRYON_TEXT, "carryon_restrictions.txt", 0.30)],
    )
    assert "适用于所有经济舱旅客" in text


def test_overreach_with_bare_dimension_removed():
    """「上述规则适用于所有舱位」只写「舱位」不带「公务」，也要删。"""
    text, _ = guard_answer(
        "公务舱改签手续费：起飞前 4 小时以内收取 10%[1]。\n\n文档未区分舱位，上述规则适用于所有舱位。",
        [json_msg(CHANGE_TEXT, "change_refund.txt", 0.30)],
    )
    assert "适用于所有舱位" not in text
    assert "文档未区分舱位" in text
    # 整句删会留下「文档未区分舱位，上述规则。」这种残句，两种实现都能过上一行断言，
    # 所以这里必须咬住残句本身。
    assert "上述规则" not in text
    assert "文档未区分舱位。" in text


PET_TEXT = "宠物运输（国内）\n需使用航空箱，每航班最多 2 只\n需提供 7 日内动物检疫合格证明"


def test_offdoc_sentence_dropped():
    """整篇有引用，中间夹一句无出处的疫苗要求 —— 删句。"""
    text, meta = guard_answer(
        "宠物运输要求：需使用航空箱，每航班最多 2 只[1]。\n\n宠物需接种狂犬病疫苗，且接种后需满 3 个月以上。",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "狂犬病疫苗" not in text
    assert "航空箱" in text
    assert meta.get("dropped_sentences")


def test_offdoc_topic_sentence_dropped_without_digits():
    """无数字但含外部主题词（输入许可）也要删。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n外籍宠物须提前向日本农林水产省申请输入许可。",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "农林水产省" not in text


def test_advice_sentence_kept():
    """建议句不是事实断言，保留。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n建议提前联系航空公司确认宠物运输舱位。",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "建议提前联系" in text


def test_topic_absent_dropped_despite_domain_overlap():
    """撞了一堆同主题词，但「农林水产省」在片段里查无此词 —— 删。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n宠物需提前在日本农林水产省官网申请检疫许可",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "农林水产省" not in text
    assert any("文档无" in d for d in meta.get("dropped_sentences", []))


def test_topic_present_in_chunk_kept():
    """「检疫」在片段里确实存在，不能因为出现主题词就删。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n需提供 7 日内动物检疫合格证明",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "检疫合格证明" in text
    assert not meta.get("dropped_sentences")


def test_boundary_disclaimer_not_dropped():
    """诚实免责句（自己说了文档里没有）不能被当编造删掉。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n日本入境检疫要求文档未包含，建议您查询日本农林水产省官网。",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "农林水产省" in text


def test_redirect_word_does_not_protect_statement():
    """「需向日本…申请」是陈述，不是「需另行向…查询」那种指路，不能当免责保护。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n- 入境前需向日本农林水产省动物检疫所申请检疫许可",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "农林水产省" not in text


def test_bullet_without_any_signal_dropped():
    """无数字、无主题词的列表项同样是断言 —— 删。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n- 部分情况需进行血清学检测",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "血清学" not in text


def test_advice_bullet_kept():
    """列表里包着的建议句仍然保留。"""
    text, meta = guard_answer(
        "宠物运输要求：每航班最多 2 只[1]。\n\n- 建议提前联系航空公司确认宠物舱位",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "建议提前联系" in text


def test_tidy_renumbers_list_after_drop():
    """删掉中间一条列表项后，编号不能留在 1. … 3.。"""
    text, meta = guard_answer(
        "宠物运输要求[1]。\n\n1. 需使用航空箱，每航班最多 2 只[1]。\n\n"
        "2. 需提供 7 日内动物检疫合格证明[1]。\n\n3. 入境前需向日本农林水产省申请检疫许可",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "农林水产省" not in text
    assert "3. " not in text
    assert "2. " in text
    assert "\n\n\n" not in text


def test_list_header_with_colon_kept():
    """分类标题项（冒号结尾）不删，否则子项会挂到错误的父项下。"""
    text, meta = guard_answer(
        "宠物运输要求[1]。\n\n1. 需使用航空箱，每航班最多 2 只[1]。\n\n2. **航空公司规定**：\n   - 短鼻犬不予承运[1]",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "航空公司规定" in text


CHECKIN_TEXT = (
    "值机时间\n国内航班柜台开放：起飞前 3 小时。\n"
    "国内航班柜台关闭：起飞前 45 分钟。\n国际航班柜台关闭：起飞前 60 分钟。"
)


def test_dimension_gap_t3():
    """T3：文档有「国际航班关闭」，没有「国际航班开放」 —— 要补提示。"""
    from app.agents import citation_guard as cg

    out, label = cg.append_dimension_gap_caveat(
        "国际航班柜台关闭时间是起飞前 60 分钟[1]。",
        "国际航班值机柜台几点开放",
        [{"index": 1, "filename": "checkin_rules.txt", "content": CHECKIN_TEXT}],
    )
    assert label == "国际航班/开放"
    assert "没有写「开放」方面的规定" in out


def test_dimension_gap_not_triggered_for_domestic():
    """P1 对照：国内 + 开放，文档写的就是这句 —— 不许加提示。"""
    from app.agents import citation_guard as cg

    out, label = cg.append_dimension_gap_caveat(
        "国内航班柜台在起飞前 3 小时开放[1]。",
        "国内航班值机柜台几点开放",
        [{"index": 1, "filename": "checkin_rules.txt", "content": CHECKIN_TEXT}],
    )
    assert label is None
    assert "上传文档提到了" not in out


def test_dimension_gap_not_triggered_when_doc_silent():
    """行李额文档根本不提国内/国际：属于「未区分维度」，不在这里插话。"""
    from app.agents import citation_guard as cg

    out, label = cg.append_dimension_gap_caveat(
        "经济舱可免费托运 20 公斤[1]。",
        "国内航班经济舱免费托运多少公斤",
        [
            {
                "index": 1,
                "filename": "baggage_allowance.txt",
                "content": "行李额\n经济舱：20 公斤，1 件。\n公务舱：30 公斤，2 件。",
            }
        ],
    )
    assert label is None


def test_disclaimer_with_tower_word_kept():
    """「航站楼 / 以…为准」是诚实收口；_UNITS 里的「楼」不该把它判成事实句删掉。"""
    lounge = "休息室位置：浦东 T1 国内出发 3 楼，B12 登机口对面乘扶梯上行 50 米"
    text, meta = guard_answer(
        """休息室位置：浦东 T1 国内出发 3 楼[1]。
其他航站楼或国际航线的休息室政策可能不同，具体以购票时的规定为准。""",
        [json_msg(lounge, "lounge_access.txt", 0.30)],
    )
    assert "以购票时的规定为准" in text


def test_bullet_naming_document_kept():
    """列表项没编号但写了文档名，算有出处。"""
    liquid = "液体限制\n每瓶不超过 100 毫升，需装入不超过 1 升的可重复封口透明袋"
    text, meta = guard_answer(
        """液体限制：每瓶不超过 100 毫升[1]。
- 液体限制适用于随身携带，具体规则来自《carryon_restrictions.txt》""",
        [json_msg(liquid, "carryon_restrictions.txt", 0.30)],
    )
    assert "carryon_restrictions.txt" in text


def test_bold_header_with_colon_kept():
    """标题项末尾是 ** 时也要认出它是标题，不能按列表项删。"""
    text, meta = guard_answer(
        """宠物运输要求：每航班最多 2 只[1]。
**补充说明：**
   - 短鼻犬不予承运[1]""",
        [json_msg(PET_TEXT, "pet_transport.txt", 0.30)],
    )
    assert "补充说明" in text


def test_same_applies_overreach_stripped():
    """T5 漏网形态：引用齐全、数字正确，错在「同样适用」把规则扩到了国际航线。"""
    from app.agents import citation_guard as cg

    text, removed = cg.strip_overreach_sentences(
        "婴儿票 10%，不占座[1]。因此，国际航班的婴儿票同样适用成人公布票价的 10% 这一标准[1]。"
    )
    assert "同样适用" not in text
    assert "10%" in text
    assert removed


def test_dim_gap_skipped_when_answer_declares_dimension():
    """答案自己说了「文档未区分公务舱与其他舱位」，不再补同义的注。"""
    from app.agents import citation_guard as cg

    out, label = cg.append_dimension_gap_caveat(
        "公务舱改签按起飞时间收费[1]。\n\n文档未区分公务舱与其他舱位。",
        "公务舱旅客改签要收多少手续费",
        [
            {
                "index": 1,
                "filename": "change_refund.txt",
                "content": "改签\n公务舱旅客按起飞时间收费。\n起飞前 4 小时以外免费。",
            }
        ],
    )
    assert label is None
    assert "上传文档提到了" not in out


def test_scope_caveat_skipped_when_answer_declares_dimension():
    """T2 复读：答案自己写了「未区分国内与国际航线。」，不该再补一条同义尾注。

    断言落在「输出逐字未变」上。若只断言「100 毫升还在」，那么
    「照旧追加尾注」这个错误实现也能通过——复读恰恰是多了一句话。
    """
    from app.agents.citation_guard import append_scope_caveat

    chunks = [
        {
            "index": 1,
            "content": "随身携带液体每瓶不超过 100 毫升，所有液体容器需装入不超过 1 升的可重复封口透明袋。",
        }
    ]
    output = "随身携带液体每瓶不超过 100 毫升[1]。\n未区分国内与国际航线。"
    guarded, label = append_scope_caveat(output, chunks)
    assert label is None
    assert guarded == output


def test_dangling_lead_clause_dropped_after_items_removed():
    """T6 悬空引导句：列表项删光后，「通常需办理：」这一截必须跟着消失。

    同时断言前一句「文档未包含…」仍在——只删引导分句，不删整行；
    如果实现改成删整行，前一句会一起没，第二条断言就会失败。
    """
    from app.agents.citation_guard import _tidy_after_drop

    text = (
        "日本入境手续（文档未覆盖）： 文档未包含日本入境的具体检疫和许可要求。"
        "根据日本入境规定，通常需办理：\n"
        "建议：\n"
        "提前 48 小时向航空公司申请，确认是否承运[1]"
    )
    tidied = _tidy_after_drop(text)
    assert "通常需办理" not in tidied
    assert "根据日本入境规定" not in tidied
    assert "文档未包含日本入境" in tidied
    assert "建议：" in tidied
    assert "提前 48 小时" in tidied


def test_dangling_lead_dropped_when_next_line_is_advice():
    """T6 第二轮：引导句下面挂的是建议，不是条目，仍要剪掉那截承诺。

    断言分两头：承诺句消失（否则就是原样复现缺陷），同时「文档未覆盖」那一句
    和后面的建议都还在（否则实现变成顺手删了有用内容）。
    """
    from app.agents.citation_guard import _tidy_after_drop

    text = (
        "日本入境手续： 文档未覆盖日本入境的具体手续[1]。"
        "根据一般规定，日本入境宠物需办理：\n"
        "建议提前联系日本驻华使领馆或相关机构获取最新入境要求，并确认航空公司是否承运该品种宠物。"
    )
    tidied = _tidy_after_drop(text)
    assert "需办理" not in tidied
    assert "根据一般规定" not in tidied
    assert "文档未覆盖日本入境" in tidied
    assert "建议提前联系日本驻华使领馆" in tidied


def test_dangling_cleanup_runs_without_any_sentence_dropped():
    """没删掉任何句子时，排版收尾也必须执行。

    这条用例专门盯「if not dropped: return output, []」那个早退：
    实现若仍在 dropped 为空时直返，悬空引导句会原样留下，第一条断言失败。
    """
    from app.agents.citation_guard import strip_offdoc_sentences

    chunks = [{"index": 1, "content": "宠物运输需使用符合规定的航空箱，每航班最多承运 2 只。"}]
    output = "特殊旅客需准备：\n建议提前 48 小时联系客服确认[1]。"
    guarded, dropped = strip_offdoc_sentences(output, chunks)
    assert dropped == []
    assert "需准备" not in guarded
    assert "建议提前 48 小时" in guarded


def test_lead_followed_by_factual_line_is_kept():
    """反证：「规则如下：」+ 一句正经说明是正常写法，不能被当成悬空剪掉。"""
    from app.agents.citation_guard import _tidy_after_drop

    text = "退票规则如下：\n机票按票面价收取 10% 手续费[1]。"
    assert _tidy_after_drop(text) == text


def test_dangling_lead_dropped_when_verb_not_in_wordlist():
    """T6 第三轮：模型写「通常需要：」，不在任何动词表里，仍要按结构剪掉。

    这条用例专门盯「靠关键词匹配」的实现：只要实现仍要求冒号前出现
    需办理/需准备/如下 这类词，这里就匹配不上，第一条断言失败。
    """
    from app.agents.citation_guard import _tidy_after_drop

    text = (
        "日本入境方面： 文档未提及日本入境的具体检疫手续。"
        "根据日本入境规定，宠物入境通常需要：\n"
        "建议： 由于日本对宠物入境有严格规定，建议您在出发前：\n"
        "- 确认宠物是否符合日本入境检疫标准[1]\n"
        "- 提前 48 小时向航空公司申请宠物托运[1]"
    )
    tidied = _tidy_after_drop(text)
    assert "通常需要" not in tidied
    assert "根据日本入境规定" not in tidied
    assert "文档未提及日本入境" in tidied
    assert "建议：" in tidied
    assert "确认宠物是否符合日本入境检疫标准" in tidied


def test_colon_heading_with_items_kept():
    """反证：冒号小标题后面跟着条目，是正常排版，一个字都不能剪。"""
    from app.agents.citation_guard import _tidy_after_drop

    text = (
        "国际航班随身行李液体限制如下：\n"
        "液体限制：\n"
        "随身携带液体每瓶不超过 100 毫升[1]\n"
        "其他相关限制：\n"
        "- 充电宝必须随身携带，且标识清晰[1]"
    )
    assert _tidy_after_drop(text) == text


# --- 航班工具：工具事实必须能进引用链 -------------------------------------

FLIGHT_PAYLOAD = {
    "found": True,
    "flight_number": "MU5121",
    "status": "scheduled",
    "dep_scheduled": "09:30",
    "dep_gate": "C12",
    "dep_terminal": "T2",
    "arr_scheduled": "11:55",
    "simulated": True,
    "disclosure": "Simulated demo data, not a real flight status.",
}


def flight_msg(**overrides):
    payload = dict(FLIGHT_PAYLOAD)
    payload.update(overrides)
    return FakeToolMessage(json.dumps(payload, ensure_ascii=False))


def test_flight_tool_result_becomes_a_chunk():
    """工具返回必须变成片段，否则这一轮对守卫等于「没检索到」-> 代检索重答。"""
    chunks = extract_chunks([flight_msg()])
    assert len(chunks) == 1
    assert chunks[0]["filename"].startswith("航班动态")
    assert chunks[0]["simulated"] is True
    # 时间与登机口要逐字在片段里，句级审核才认得出答案里的那句不是离题句。
    assert "09:30" in chunks[0]["content"] and "C12" in chunks[0]["content"]


def test_not_found_payload_adds_no_chunk():
    """查不到不等于有片段：不能凭空造一条证据出来。"""
    assert extract_chunks([flight_msg(found=False)]) == []


def test_flight_values_survive_the_guard():
    """答案里的 09:30 / C12 不能被删，也不能被整篇换成拒答。"""
    answer = "MU5121 计划起飞 09:30，登机口 C12，航站楼 T2。"
    text, meta = guard_answer(answer, [flight_msg()])
    assert text != REFUSAL_TEXT
    assert "09:30" in text and "C12" in text
    assert meta["simulated_flight"] is True


def test_simulated_disclosure_is_prepended_once():
    """没声明的补一句，已经说过的不能补第二遍。"""
    silent = "MU5121 计划起飞 09:30，登机口 C12。"
    text, _ = guard_answer(silent, [flight_msg()])
    assert "模拟" in text
    assert text.count("模拟") == 1

    said = "这是模拟演示数据。MU5121 计划起飞 09:30，登机口 C12。"
    text2, _ = guard_answer(said, [flight_msg()])
    assert text2.count("模拟") == 1


# --- 16.27 工具调用残留 -------------------------------------------------------

TOOL_MARKUP = (
    '<tool_call>{"name": "get_flight_status", "arguments": {"flight_number": "MU5121"}}</tool_call>'
)


def test_tool_call_markup_is_removed():
    """整块的 <tool_call> 进正文要清掉，紧跟在后面的答案要留下。"""
    answer = TOOL_MARKUP + "MU5121 计划起飞 09:30，登机口 C12。"
    text, meta = guard_answer(answer, [flight_msg()])
    assert "tool_call" not in text
    assert "arguments" not in text
    assert "09:30" in text and "C12" in text
    assert meta["stripped_tool_markup"] >= 1


def test_unclosed_tool_call_payload_is_removed():
    """没写闭合标签的半截 JSON 也不能留在答案里。"""
    answer = 'MU5121 计划起飞 09:30。{"name": "get_flight_status", "arguments": {"flight_number": "MU5121"}}'
    text, _ = guard_answer(answer, [flight_msg()])
    assert '"arguments"' not in text
    assert "09:30" in text


def test_dangling_tag_and_bracket_are_gone():
    """真实那一句的形状：删句只删了半截，剩 "</tool_call>" 和 "}" 挂在答案里。"""
    answer = (
        "}</tool_call>模拟演示数据，不是真实航班状态。"
        "MU5121 计划今天 09:30 从 T2 机场的 C12 号登机口起飞。"
    )
    text, _ = guard_answer(answer, [flight_msg()])
    assert "tool_call" not in text
    assert not text.lstrip().startswith(("}", "）", ")", "]", ">", "，"))
    assert "09:30" in text and "C12" in text


def test_plain_answer_is_untouched():
    """没有工具残留的答案要逐字不变，清洗器不能顺手改标点。"""
    from app.agents.citation_guard import strip_tool_markup

    answer = "MU5121 计划起飞 09:30，登机口 C12。"
    cleaned, removed = strip_tool_markup(answer)
    assert cleaned == answer
    assert removed == 0


# --- 16.28 工具值不进出口引用列表 ---------------------------------------------


def test_flight_value_gets_no_marker():
    """工具值不是文档：答案里不该挂 [1]。"""
    text, meta = guard_answer("MU5121 计划起飞 09:30，登机口 C12。", [flight_msg()])
    assert "[1]" not in text
    assert meta["injected"] == 0
    assert "09:30" in text and "C12" in text


def test_synthetic_chunk_stays_out_of_citations():
    """前端引用列表里不能出现「航班动态（模拟数据）」拼出来的那句话。"""
    _, meta = guard_answer("MU5121 计划起飞 09:30，登机口 C12。", [flight_msg()])
    assert meta["citations"] == []
    assert meta["chunks"] == 1


def test_document_chunk_still_gets_marker():
    """文档该补标照样补，别为了工具值把整条补标关掉。"""
    text, meta = guard_answer("改签收取票面价 10% 的手续费。", [json_msg()])
    assert "[1]" in text
    assert meta["injected"] >= 1


def test_document_index_starts_at_one_when_flight_comes_first():
    """工具先调、文档后到，文档编号仍从 1 开始——编号错位就是引错片段。"""
    _, meta = guard_answer("改签收取票面价 10% 的手续费。", [flight_msg(), json_msg()])
    assert meta["citations"][0]["filename"] == "change_refund.txt"


# --- 16.29 悬空编号 -----------------------------------------------------------


def test_orphan_marker_is_dropped():
    """只有工具片段时，模型自己写的 [1] 指不到任何来源，要删掉。"""
    answer = (
        "模拟演示数据，不是真实航班状态。MU5121 计划今天 09:30 从 T2 机场的 C12 号登机口起飞。[1]"
    )
    text, meta = guard_answer(answer, [flight_msg()])
    assert "[1]" not in text
    assert meta["dropped_orphan_citations"] is True
    assert "09:30" in text and "C12" in text


def test_footnote_line_is_dropped_with_the_marker():
    """脚注行 "[1] Simulated demo data..." 整行删掉，正文保留。"""
    answer = (
        "MU5121 计划今天 09:30 从 T2 机场的 C12 号登机口起飞。[1]\n"
        "[1] Simulated demo data, not a real flight status."
    )
    text, _ = guard_answer(answer, [flight_msg()])
    assert "Simulated demo data" not in text
    assert "09:30" in text and "C12" in text


def test_document_marker_survives():
    """有文档来源时编号能对上，不能跟着一起删。"""
    text, meta = guard_answer("改签收取票面价 10% 的手续费。", [json_msg()])
    assert "[1]" in text
    assert meta["citations"] and "dropped_orphan_citations" not in meta


def test_plain_text_without_any_marker_is_untouched():
    """本来就没有编号的答案，不能被收尾逻辑改标点。"""
    answer = "MU5121 计划起飞 09:30，登机口 C12。"
    text, meta = guard_answer(answer, [flight_msg()])
    assert "09:30" in text and "C12" in text
    assert "[1]" not in text
    # 本来就没编号可删，所以不该打「删过」的标记
    assert "dropped_orphan_citations" not in meta
    assert text.endswith("登机口 C12。")


# --- 16.31 只有工具证据时的出口检查 ------------------------------------------


def test_tool_only_evidence_flag():
    """只有航班片段：标记为 True，出口的"无引用事实"检查应跳过。"""
    _, meta = guard_answer("MU5121 计划今天 09:30 从 T2 机场的 C12 号登机口起飞。", [flight_msg()])
    assert meta["tool_only_evidence"] is True
    assert meta["refused"] is False


def test_document_evidence_flag_is_false():
    """只有文档片段：标记为 False，编造照样拦。"""
    _, meta = guard_answer("改签收取票面价 10% 的手续费。", [json_msg()])
    assert meta["tool_only_evidence"] is False


def test_mixed_evidence_flag_is_false():
    """同轮既有文档又有工具：不能因为工具在场就放过编造。"""
    _, meta = guard_answer("改签收取票面价 10% 的手续费。", [flight_msg(), json_msg()])
    assert meta["tool_only_evidence"] is False
