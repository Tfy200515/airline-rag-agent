import asyncio
import logging
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.managed import RemainingSteps
from langgraph.prebuilt import ToolNode
from openai import APITimeoutError
from openai import RateLimitError as OpenAIRateLimitError

from app.agents.context import (
    reset_current_active_kb_ids,
    reset_current_user_id,
    set_current_active_kb_ids,
    set_current_user_id,
)
from app.agents.prompts import get_system_prompt_with_rag
from app.agents.tools.flight_status import register_flight_status_tools
from app.agents.tools.search_documents import search_documents
from app.agents.utils import get_current_datetime
from app.core.config import settings

logger = logging.getLogger(__name__)


class AgentContext(TypedDict, total=False):
    """Runtime context passed via config to the graph."""

    user_id: str | None
    user_name: str | None
    active_kb_ids: list[str] | None
    metadata: dict[str, Any]


def _context_active_kb_ids(agent_context: AgentContext) -> list[UUID] | None:
    """Parse the knowledge-base scope out of the runtime context.

    Missing or empty scope means "no restriction": every file the user owns stays
    searchable, which is what the evaluation harness and older clients expect.
    """
    raw = agent_context.get("active_kb_ids")
    if not raw:
        return None
    parsed: list[UUID] = []
    for item in raw:
        try:
            parsed.append(UUID(str(item)))
        except (ValueError, TypeError):
            logger.warning("Invalid knowledge base id in agent context: %r", item)
    return parsed or None


def _context_user_id(agent_context: AgentContext) -> UUID | None:
    """Parse the acting user id out of the runtime context."""
    raw = agent_context.get("user_id")
    if not raw:
        return None
    try:
        return UUID(str(raw))
    except (ValueError, TypeError):
        logger.warning("Invalid user_id in agent context: %r", raw)
        return None


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    remaining_steps: RemainingSteps


@tool
def current_datetime() -> dict[str, str]:
    """Get the current date and time.

    Use this tool when you need to know the current date or time.
    """
    return get_current_datetime()


ALL_TOOLS: list[object] = [
    current_datetime,
    search_documents,
    # 航班动态工具默认不注册（FLIGHT_DATA_PROVIDER=off）；启用时才多这一个，
    # 因此既有评测看到的工具列表一格不动。
    *register_flight_status_tools(),
]


class LangGraphAssistant:
    def __init__(
        self,
        model_name: str | None = None,
        temperature: float | None = None,
        system_prompt: str | None = None,
        thinking_effort: str | None = None,
    ):
        self.model_name = model_name or settings.AI_MODEL
        self.temperature = temperature or settings.AI_TEMPERATURE
        # Extended-thinking effort for reasoning-capable models (Claude
        # extended thinking, OpenAI o-series). ``None`` keeps the model in
        # plain mode.
        self.thinking_effort = (
            thinking_effort
            if thinking_effort is not None
            else (settings.AI_THINKING_EFFORT if settings.AI_THINKING_ENABLED else None)
        )
        self.system_prompt = system_prompt or get_system_prompt_with_rag()
        self._model = self._create_model()
        self._graph = None
        self._checkpointer = MemorySaver()

    def _create_model(self) -> BaseChatModel:
        # OpenAI: ``reasoning`` is honored only by the Responses API. Summary
        # blocks stream through as content; the model never returns raw CoT.
        openai_kwargs: dict[str, Any] = {}
        if self.thinking_effort:
            openai_kwargs["reasoning"] = {
                "effort": self.thinking_effort,
                "summary": "auto",
            }
            openai_kwargs["use_responses_api"] = True
            openai_kwargs["output_version"] = "responses/v1"
        model = ChatOpenAI(
            model=self.model_name,
            temperature=self.temperature,
            api_key=settings.OPENAI_API_KEY,
            base_url=settings.OPENAI_BASE_URL or None,
            # 实测模型拥塞时单次响应可达 140 秒，阈值必须高于它，
            # 否则正常回答会被误判超时。真正不返回时 180 秒失败，而不是永久挂住。
            timeout=180.0,
            # 本类已有自己的 429 退避循环（2/4/8 秒），关掉 SDK 内部重试避免叠加放大。
            max_retries=0,
            **openai_kwargs,
        )

        return model.bind_tools(ALL_TOOLS)

    async def _agent_node(self, state: AgentState) -> dict[str, list[AnyMessage]]:
        if state.get("remaining_steps", 10) <= 2:
            return {
                "messages": [
                    AIMessage(
                        content="I've reached my step limit and cannot continue reasoning. Here is what I found so far."
                    )
                ]
            }

        messages = [SystemMessage(content=self.system_prompt), *state["messages"]]

        max_retries = 3
        backoff_seconds = [2, 4, 8]
        # 超时只补一次：单次阈值就是 180 秒，再叠三次退避会让用户干等十分钟以上。
        max_timeout_retries = 1
        timeout_attempt = 0
        response = None
        for attempt in range(max_retries + 1):
            try:
                response = await self._model.ainvoke(messages)
                break
            except APITimeoutError:
                if timeout_attempt >= max_timeout_retries:
                    raise
                timeout_attempt += 1
                wait = backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                logger.warning(
                    "Chat model request timed out, retrying in %ss (timeout retry %d/%d)",
                    wait,
                    timeout_attempt,
                    max_timeout_retries,
                )
                await asyncio.sleep(wait)
            except OpenAIRateLimitError:
                if attempt == max_retries:
                    raise
                wait = backoff_seconds[attempt]
                logger.warning(
                    "Chat model 429 rate limited, retrying in %ss (attempt %d/%d)",
                    wait,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(wait)

        logger.info(
            "Agent processed message - Tool calls: %d",
            len(response.tool_calls) if hasattr(response, "tool_calls") else 0,
        )

        return {"messages": [response]}

    def _should_continue(self, state: AgentState) -> Literal["tools", "__end__"]:
        messages = state["messages"]
        last_message = messages[-1]

        if hasattr(last_message, "tool_calls") and last_message.tool_calls:
            logger.info("Continuing to tools - %d tool(s) to execute", len(last_message.tool_calls))
            return "tools"

        logger.info("No tool calls - ending conversation")
        return "__end__"

    def _build_graph(self) -> CompiledStateGraph:
        workflow = StateGraph(AgentState)

        workflow.add_node("agent", self._agent_node)
        workflow.add_node("tools", ToolNode(ALL_TOOLS))

        workflow.add_edge(START, "agent")
        workflow.add_conditional_edges(
            "agent",
            self._should_continue,
            {"tools": "tools", "__end__": END},
        )
        workflow.add_edge("tools", "agent")

        return workflow.compile(checkpointer=self._checkpointer)

    @property
    def graph(self) -> CompiledStateGraph:
        if self._graph is None:
            self._graph = self._build_graph()
        return self._graph

    @staticmethod
    def _convert_history(
        history: list[dict[str, str]] | None,
    ) -> list[HumanMessage | AIMessage | SystemMessage]:
        messages: list[HumanMessage | AIMessage | SystemMessage] = []

        for msg in history or []:
            if msg["role"] == "user":
                messages.append(HumanMessage(content=msg["content"]))
            elif msg["role"] == "assistant":
                messages.append(AIMessage(content=msg["content"]))
            elif msg["role"] == "system":
                messages.append(SystemMessage(content=msg["content"]))

        return messages

    async def run(
        self,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        context: AgentContext | None = None,
        thread_id: str = "default",
    ) -> tuple[str, list[Any], AgentContext, dict[str, Any]]:
        messages = self._convert_history(history)
        messages.append(HumanMessage(content=user_input))

        agent_context: AgentContext = context if context is not None else {}

        logger.info("Running agent with user input: %s...", user_input[:100])

        config = {
            "configurable": {
                "thread_id": thread_id,
                **agent_context,
            }
        }
        token = set_current_user_id(_context_user_id(agent_context))
        kb_token = set_current_active_kb_ids(_context_active_kb_ids(agent_context))
        try:
            result = await self.graph.ainvoke({"messages": messages}, config=config)
        finally:
            reset_current_user_id(token)
            reset_current_active_kb_ids(kb_token)

        output = ""
        tool_events: list[Any] = []
        all_messages = result.get("messages", [])

        for message in all_messages:
            if isinstance(message, AIMessage):
                if message.content:
                    output = (
                        message.content
                        if isinstance(message.content, str)
                        else str(message.content)
                    )
                if hasattr(message, "tool_calls") and message.tool_calls:
                    tool_events.extend(message.tool_calls)

        # 代码级引用守卫 + 接地兜底：判定与 stream() 共用 guard_output()，
        # 避免评测链路和生产链路各走一套口径。
        output, guard_meta = await self.guard_output(
            output, all_messages, user_input, agent_context
        )

        logger.info("Agent run complete. Output length: %d chars", len(output))

        # 第 4 个返回值是守卫星数据：评测用它核对编号映射，
        # 不算进 tool_events，避免被当成工具调用计数。
        return output, tool_events, agent_context, guard_meta

    async def guard_output(
        self,
        output: str,
        all_messages: list[Any],
        user_input: str,
        agent_context: AgentContext | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """引用补标 + 无据拒答。run() 与 stream() 共用，两套链路同一口径。

        返回 (定稿文本, guard_meta)。guard_meta["citations"] 给出
        编号 -> 文件名 + 片段正文的映射，供前端把 [n] 做成可点。
        """
        if not (output or "").strip():
            return output, {}

        from app.agents.citation_guard import (
            REFUSAL_TEXT,
            guard_answer,
            has_uncited_concrete_facts,
            looks_like_refusal,
            strip_citations,
        )

        guard_meta: dict[str, Any] = {}
        output, guard_meta = guard_answer(output, all_messages)

        # 自我介绍类问题（你好 / 你能做什么 / 你是谁）不进文档接地：
        # 这类答案讲的是「我能帮你查什么」，天生没有文档出处；走代检索重答后，
        # 每句能力描述都会被「无锚定」规则判成编造，整篇换成拒答。
        # 直接清掉编号原样返回——寒暄答案挂一个指向某篇文档的编号本身就是误导。
        from app.agents.grounding import is_meta_question

        if is_meta_question(user_input):
            guard_meta["refused"] = False
            guard_meta.pop("citations", None)
            output = strip_citations(output)
            logger.warning("guard: meta question, skipped grounding")
            return output, guard_meta

        if not guard_meta["chunks"]:
            from app.agents.grounding import enforce_grounding

            output, guard_meta = await enforce_grounding(
                output=output,
                user_input=user_input,
                agent_context=agent_context if agent_context is not None else {},
                model=self._model,
                system_prompt=self.system_prompt,
                meta=guard_meta,
            )
        best = guard_meta.get("best_distance")
        # 拒答保留模型自己的说明，但不带引用编号：编号指向单篇文档，
        # 支撑不了"全部文档都没有"这种结论，带着反而像有出处的答案。
        if looks_like_refusal(output):
            stripped = strip_citations(output)
            if stripped != output:
                logger.warning("guard: refusal answer carried citation markers, stripped")
            output = stripped

        # 最后一道确定性收口：没有任何编号、却把用户指去官网/客服这类文档之外的
        # 渠道，又没写明「文档中不包含」——这类答案既没承认知识库里没有，又暗示了
        # 文档之外的能力。它不含事实句，should_refuse 钩不到；实测同一道题两次采样
        # 会给出两种措辞，提示词层面改不动，只能在出口按形状统一换成标准拒答。
        from app.agents.grounding import refuses_deflection

        if refuses_deflection(output):
            logger.warning(
                "guard: answer deflected to external channel without citations, refusing"
            )
            guard_meta["refused"] = True
            guard_meta["reason"] = "deflected_to_external"
            guard_meta.pop("citations", None)
            output = REFUSAL_TEXT

        # 第二道出口检查：答案里报了具体数字/编号，却一条引用都没有。
        # 整篇无锚定的闸门靠 looks_factual 认句子，认不出「股票代码是 MU，600115」
        # 这种没有单位的裸编号；这里用形态判断补上，宁可拒答也不放编造事实出去。
        # 只有工具证据时，答案里的数字来自工具，不挂编号是设计，不是编造。
        if (
            has_uncited_concrete_facts(output)
            and not looks_like_refusal(output)
            and not guard_meta.get("tool_only_evidence")
        ):
            logger.warning("guard: answer states concrete facts without any citation, refusing")
            guard_meta["refused"] = True
            guard_meta["reason"] = "uncited_concrete_facts"
            guard_meta.pop("citations", None)
            output = REFUSAL_TEXT

        logger.info(
            "Citation guard: chunks=%d best_distance=%s injected=%d unsupported=%d refused=%s",
            guard_meta.get("chunks", 0),
            "-" if best is None else round(best, 4),
            guard_meta.get("injected", 0),
            len(guard_meta.get("unsupported") or []),
            guard_meta.get("refused", False),
        )
        return output, guard_meta

    async def stream(
        self,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        context: AgentContext | None = None,
        thread_id: str = "default",
    ):
        messages = self._convert_history(history)
        messages.append(HumanMessage(content=user_input))

        agent_context: AgentContext = context if context is not None else {}

        config = {
            "configurable": {
                "thread_id": thread_id,
                **agent_context,
            }
        }

        logger.info("Starting stream for user input: %s...", user_input[:100])
        token = set_current_user_id(_context_user_id(agent_context))
        kb_token = set_current_active_kb_ids(_context_active_kb_ids(agent_context))
        try:
            async for stream_mode, data in self.graph.astream(
                {"messages": messages},
                config=config,
                stream_mode=["messages", "updates", "values"],
            ):
                yield stream_mode, data
        finally:
            reset_current_user_id(token)
            reset_current_active_kb_ids(kb_token)


def get_agent(
    model_name: str | None = None,
    thinking_effort: str | None = None,
) -> LangGraphAssistant:
    return LangGraphAssistant(model_name=model_name, thinking_effort=thinking_effort)


async def run_agent(
    user_input: str,
    history: list[dict[str, str]],
    context: AgentContext | None = None,
    thread_id: str = "default",
) -> tuple[str, list[Any], AgentContext]:
    agent = get_agent()
    return await agent.run(user_input, history, context, thread_id)
