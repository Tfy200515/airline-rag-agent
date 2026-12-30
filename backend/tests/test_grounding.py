"""grounding 的回归测试：代检索兜底与无据拒答。

数据库、embedding、模型全部替身化，不连库、不调模型。
grounding 内部按需导入 app.db.session 等模块，所以这里把替身塞进 sys.modules。
"""

import asyncio
import sys
import types
import uuid

import pytest

from app.agents import citation_guard as cg
from app.agents.grounding import (
    PROBE_TOP_K,
    declares_document_boundary,
    enforce_grounding,
    format_context,
    is_meta_question,
    probe_chunks,
    redirects_to_external_channel,
    refuses_deflection,
    should_refuse,
)

INFANT = (
    "婴儿票按同行成人对应舱位票价的 10% 收费，不单独占座；"
    "需要占座时按儿童票计价，每个航班婴儿摇篮数量有限。"
)
USER_ID = str(uuid.uuid4())
CTX = {"user_id": USER_ID}


class FakeMessage:
    def __init__(self, content):
        self.content = content


class FakeModel:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.last = None

    async def ainvoke(self, messages):
        self.calls += 1
        self.last = messages
        return FakeMessage(self.reply)


class BoomModel:
    async def ainvoke(self, messages):
        raise RuntimeError("model down")


@pytest.fixture
def stub_retrieval(monkeypatch):
    """把 grounding 内部按需导入的三个模块换成替身，返回可改写的 state。"""
    state = {"rows": [], "raise": False}

    async def fake_embed(text):
        return [0.1, 0.2, 0.3]

    async def fake_search(db, *, query_embedding, user_id, top_k=5):
        if state["raise"]:
            raise RuntimeError("db down")
        return state["rows"]

    class Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    def get_db_context():
        return Ctx()

    db_pkg = types.ModuleType("app.db")
    db_session = types.ModuleType("app.db.session")
    db_session.get_db_context = get_db_context
    repo_pkg = types.ModuleType("app.repositories")
    repo = types.ModuleType("app.repositories.document_chunk")
    repo.search_similar = fake_search
    svc_pkg = types.ModuleType("app.services")
    emb = types.ModuleType("app.services.embedding")
    emb.embed_query = fake_embed

    for name, mod in (
        ("app.db", db_pkg),
        ("app.db.session", db_session),
        ("app.repositories", repo_pkg),
        ("app.repositories.document_chunk", repo),
        ("app.services", svc_pkg),
        ("app.services.embedding", emb),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    return state


def run(coro):
    return asyncio.run(coro)


# --- 纯函数 ---------------------------------------------------------------


def test_probe_top_k_is_five():
    assert PROBE_TOP_K == 5


def test_format_context_numbers_and_labels_sources():
    text = format_context(
        [
            {"index": 1, "filename": "a.txt", "content": "X"},
            {"index": 2, "filename": "b.txt", "content": "Y"},
        ]
    )
    assert "[1] 来源：a.txt" in text
    assert "[2] 来源：b.txt" in text


def test_should_refuse_only_factual_claims():
    assert should_refuse("婴儿票价是成人票价的 10%。")
    assert not should_refuse("你好！我可以帮你查航班、行李和改签政策。")
    assert not should_refuse(cg.REFUSAL_TEXT)


# --- probe ----------------------------------------------------------------


def test_probe_returns_numbered_chunks(stub_retrieval):
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.33}]
    chunks = run(probe_chunks("两岁以下的婴儿票价是多少", USER_ID))
    assert len(chunks) == 1
    assert chunks[0]["index"] == 1
    assert chunks[0]["filename"] == "infant_child.txt"


def test_probe_without_user_id_returns_empty(stub_retrieval):
    assert run(probe_chunks("q", None)) == []


def test_probe_survives_db_failure(stub_retrieval):
    stub_retrieval["raise"] = True
    assert run(probe_chunks("q", USER_ID)) == []


# --- 重答 ---------------------------------------------------------------


def test_hit_regenerates_and_attaches_marker(stub_retrieval):
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.33}]
    model = FakeModel("婴儿票按成人票价 10% 收费，不单独占座。需要占座时按儿童票计价。")
    out, meta = run(
        enforce_grounding(
            output="两岁以下的婴儿票价是成人票价的 10%。",
            user_input="两岁以下的婴儿票价是多少",
            agent_context=CTX,
            model=model,
            system_prompt="你是航空客服。",
            meta={"chunks": 0, "injected": 0, "unsupported": []},
        )
    )
    assert model.calls == 1
    assert meta["regenerated"] is True
    assert "不单独占座" in out
    assert out.count("[1]") >= 1
    assert meta["probe_chunks"] == 1


def test_regenerate_failure_keeps_original(stub_retrieval):
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.33}]
    out, meta = run(
        enforce_grounding(
            output="婴儿票价是成人票价的 10%。",
            user_input="q",
            agent_context=CTX,
            model=BoomModel(),
            system_prompt="s",
        )
    )
    assert out == "婴儿票价是成人票价的 10%。"
    assert meta["regenerated"] is False


def test_far_distance_still_regenerates(stub_retrieval):
    """距离 0.78 仍是该用那篇文档的题，不能拿距离当闸门。"""
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.78}]
    model = FakeModel("婴儿票按成人票价 10% 收费，不单独占座。")
    out, meta = run(
        enforce_grounding(
            output="婴儿票价是成人票价的一成。",
            user_input="婴儿票价多少",
            agent_context=CTX,
            model=model,
            system_prompt="s",
        )
    )
    assert meta["regenerated"] is True
    assert model.calls == 1
    assert "10%" in out


def test_regenerated_refusal_wording_is_normalized(stub_retrieval):
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.40}]
    out, meta = run(
        enforce_grounding(
            output="我们目前没有公开的股票代码信息。这是通用航空知识，无法从上传的文档中获取。",
            user_input="你们的股票代码是多少",
            agent_context=CTX,
            model=FakeModel("我们目前没有公开的股票代码信息，无法从上传的文档中获取。"),
            system_prompt="s",
        )
    )
    assert out == cg.REFUSAL_TEXT
    assert meta["refused"] is True


def test_regenerated_fabrication_is_refused(stub_retrieval):
    stub_retrieval["rows"] = [{"content": INFANT, "filename": "infant_child.txt", "distance": 0.33}]
    out, meta = run(
        enforce_grounding(
            output="x",
            user_input="你们的股票代码是多少",
            agent_context=CTX,
            model=FakeModel("根据一般航空知识，东方航空的股票代码是 600115.SH，港交所是 0386.HK。"),
            system_prompt="s",
        )
    )
    assert meta["refused"] is True
    assert out == cg.REFUSAL_TEXT


# --- 没检索到 -----------------------------------------------------------


def test_empty_probe_refuses_factual_answer(stub_retrieval):
    stub_retrieval["rows"] = []
    out, meta = run(
        enforce_grounding(
            output="东方航空的股票代码是 600115.SH。",
            user_input="你们的股票代码是多少",
            agent_context=CTX,
            model=FakeModel("不该被调用"),
            system_prompt="s",
        )
    )
    assert out == cg.REFUSAL_TEXT
    assert meta["refused"] is True
    assert "文档中没有" in cg.REFUSAL_TEXT


def test_empty_probe_leaves_greeting_untouched(stub_retrieval):
    stub_retrieval["rows"] = []
    out, meta = run(
        enforce_grounding(
            output="你好！有什么可以帮你的吗？",
            user_input="你好",
            agent_context=CTX,
            model=FakeModel("不该被调用"),
            system_prompt="s",
        )
    )
    assert out.startswith("你好")
    assert meta["refused"] is False


# --- 出口收口：没有编号却把用户指去官网的答案统一拒答 --------------------------


def test_deflected_answer_is_refused_shape():
    """负样本失败那次的形态：无编号 + 指去官网 + 未声明文档边界。"""
    text = (
        "我无法提供准确的股票代码信息，因为这需要知道您具体指的是哪家航空公司。"
        "如果您需要查询特定航空公司的股票代码，建议访问该航空公司的官方网站或证券交易所。"
    )
    assert redirects_to_external_channel(text) is True
    assert declares_document_boundary(text) is False
    assert refuses_deflection(text) is True


def test_answer_with_citation_markers_is_not_refused():
    """有编号说明有出处，指向文档里的片段，不能改写。"""
    assert refuses_deflection("MU5121 的登机口是 B12[1]，建议提前 20 分钟到达。") is False


def test_boundary_declaration_is_not_rewritten():
    assert declares_document_boundary(cg.REFUSAL_TEXT) is True
    assert refuses_deflection(cg.REFUSAL_TEXT) is False


def test_clarifying_question_is_not_refused():
    """要用户补信息、但没指去外部渠道的追问，不该被当成指路。"""
    assert refuses_deflection("请提供您的航班号或订单号，我再帮您确认。") is False


def test_greeting_is_not_refused():
    assert refuses_deflection("你好！我可以帮你查航班、行李和改签政策。") is False


def test_meta_question_is_recognized():
    """自我介绍/能力询问不走文档接地，否则「你能做什么」会被判成编造。"""
    assert is_meta_question("你能做什么")
    assert is_meta_question("你是谁？")
    assert is_meta_question(" 你 能 干 什 么 ")
    assert not is_meta_question("经济舱免费托运多少公斤")
    assert not is_meta_question("充电宝可以托运吗")


def test_deflection_not_refused_when_answer_says_not_collected():
    """「未收录 + 建议查询官网」是已交代边界，不该整条拒答。"""
    text = "浦东 T2 航站楼的休息室信息未收录，建议您查询机场官网或联系机场服务台。"
    assert not refuses_deflection(text)


def test_deflection_still_refused_for_bare_redirect():
    """纯指路外部、不提文档口径的答案仍然拒答。"""
    text = "请访问我们的官网或拨打客服电话查询。"
    assert refuses_deflection(text)
