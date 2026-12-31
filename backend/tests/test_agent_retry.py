"""模型调用的重试策略：429 按 2/4/8 退避重试 3 次，超时只补 1 次。

两个上限各自独立计数，互不挤占；第二次超时直接抛出，让上层标 ERROR 而不是无限等。
"""

import asyncio

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from openai import APITimeoutError, RateLimitError

from app.agents import langgraph_assistant as mod
from app.agents.langgraph_assistant import LangGraphAssistant


class _ScriptedModel:
    """按队列依次返回消息或抛异常，记录被调了几次。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def ainvoke(self, messages):
        item = self.script.pop(0)
        self.calls += 1
        if isinstance(item, BaseException):
            raise item
        return item


def _timeout_error():
    return APITimeoutError(request=httpx.Request("POST", "http://model.local/v1/chat/completions"))


def _rate_limit_error():
    return RateLimitError(
        "429 Too Many Requests",
        response=httpx.Response(
            429, request=httpx.Request("POST", "http://model.local/v1/chat/completions")
        ),
        body=None,
    )


def _assistant(model):
    # 绕开 __init__：不构造真实 ChatOpenAI，只注入替身模型和提示词。
    assistant = LangGraphAssistant.__new__(LangGraphAssistant)
    assistant._model = model
    assistant.system_prompt = "system"
    return assistant


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    return slept


def test_timeout_is_retried_once_then_succeeds(_fast_sleep):
    model = _ScriptedModel([_timeout_error(), AIMessage(content="ok")])
    result = asyncio.run(_assistant(model)._agent_node({"messages": [HumanMessage("hi")]}))
    assert model.calls == 2
    assert result["messages"][0].content == "ok"
    assert len(_fast_sleep) == 1


def test_second_timeout_is_raised(_fast_sleep):
    model = _ScriptedModel([_timeout_error(), _timeout_error()])
    with pytest.raises(APITimeoutError):
        asyncio.run(_assistant(model)._agent_node({"messages": [HumanMessage("hi")]}))
    assert model.calls == 2


def test_rate_limit_still_retries_three_times(_fast_sleep):
    model = _ScriptedModel([_rate_limit_error()] * 3 + [AIMessage(content="ok")])
    result = asyncio.run(_assistant(model)._agent_node({"messages": [HumanMessage("hi")]}))
    assert model.calls == 4
    assert result["messages"][0].content == "ok"


def test_rate_limit_exhaustion_raises(_fast_sleep):
    model = _ScriptedModel([_rate_limit_error()] * 4)
    with pytest.raises(RateLimitError):
        asyncio.run(_assistant(model)._agent_node({"messages": [HumanMessage("hi")]}))
    assert model.calls == 4
