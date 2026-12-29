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
    enforce_grounding,
    format_context,
    probe_chunks,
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
