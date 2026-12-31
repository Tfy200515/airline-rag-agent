"""Per-connection AI agent session (LangGraph)."""

import asyncio
import contextlib
import logging
from typing import Any, ClassVar
from uuid import UUID

from fastapi import WebSocket, WebSocketDisconnect
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.messages.ai import add_usage
from sqlalchemy import select

from app.agents.langgraph_assistant import AgentContext, get_agent
from app.core.exceptions import AuthorizationError, NotFoundError
from app.db.models.conversation import Conversation
from app.db.models.user import User
from app.db.session import get_db_context
from app.services.agent import (
    persist_assistant_turn,
    persist_user_turn,
    send_event,
)

logger = logging.getLogger(__name__)


class AgentSession:
    """One WebSocket session with the LangGraph ReAct agent."""

    # Control frames this session implements, beyond `stop`. Anything else with
    # a `type` is ignored rather than treated as a prompt.
    _HANDLED_FRAME_TYPES: ClassVar[frozenset[str]] = frozenset({"message"})

    def __init__(
        self,
        websocket: WebSocket,
        user: User,
    ) -> None:
        self.websocket = websocket
        self.user = user
        self.conversation_history: list[dict[str, str]] = []
        self.context: AgentContext = {}
        self.context["user_id"] = str(user.id) if user else None
        self.context["user_name"] = user.email if user else None
        self.current_conversation_id: str | None = None
        self._last_usage_metadata: Any = None
        # TODO: reasoning is streamed to the UI (thinking_delta) but not collected for
        # persistence here — Message.thinking stays empty for this framework. The text is
        # already extracted below; accumulate it per turn and pass it to
        # persist_assistant_turn(thinking=...) like the PydanticAI session does.
        self._thinking_streamed: bool = False
        self._turn_task: asyncio.Task[None] | None = None

    @staticmethod
    def _valid_kb_ids(raw: Any) -> list[str]:
        """Keep only well-formed UUIDs.

        The retrieval query binds these as ``CAST(:kb_i AS uuid)``; a malformed id
        would turn the whole search into a SQL error, so drop it early instead.
        """
        if not isinstance(raw, (list, tuple)):
            return []
        out: list[str] = []
        for item in raw:
            try:
                out.append(str(UUID(str(item))))
            except (ValueError, AttributeError, TypeError):
                logger.warning("Ignoring malformed knowledge base id: %r", item)
        return out

    async def _persist_active_kb_ids(self, ids: list[str]) -> None:
        """Write a first-turn selection onto the conversation row.

        Best effort: if it fails the turn still runs with the in-memory scope, we
        just log it. Persisting matters because the next turn may send no scope at
        all, and then the row is the only thing that says what to search.
        """
        conv_id = self.current_conversation_id
        if not conv_id:
            return
        try:
            async with get_db_context() as db:
                row = await db.execute(select(Conversation).where(Conversation.id == UUID(conv_id)))
                conversation = row.scalar_one_or_none()
                if conversation is None:
                    return
                conversation.active_knowledge_base_ids = ids
                db.add(conversation)
                await db.flush()
        except Exception as e:
            logger.warning("Failed to persist active knowledge bases: %s", e)

    async def _bind_active_kb_ids(
        self,
        override: list[str] | None = None,
        persist: bool = False,
    ) -> None:
        """Decide which knowledge bases this turn searches.

        Two sources of truth exist and this is where they are reconciled:

        * ``override`` — the client's draft selection, sent with the frame. For the
          very first turn of a new conversation this is the *only* source, because
          the row was created moments ago and has no scope yet.
        * the conversation row — written by ``PATCH /conversations/{id}`` when the
          user toggles later, and by ``_persist_active_kb_ids`` right below.

        A non-empty ``override`` wins and is written back, so the UI and the row
        never drift apart. An unset or empty scope means "no restriction": retrieval
        keeps searching every file the user owns, exactly as before this feature.
        """
        conv_id = self.current_conversation_id
        self.context.pop("active_kb_ids", None)

        requested = self._valid_kb_ids(override)
        if requested:
            self.context["active_kb_ids"] = requested
            if persist:
                await self._persist_active_kb_ids(requested)
            return

        if not conv_id:
            return
        try:
            async with get_db_context() as db:
                row = await db.execute(
                    select(Conversation.active_knowledge_base_ids).where(
                        Conversation.id == UUID(conv_id)
                    )
                )
                ids = row.scalar_one_or_none()
        except Exception as e:
            logger.warning("Failed to load active knowledge bases: %s", e)
            return
        values = [str(item) for item in ids] if ids else []
        if values:
            self.context["active_kb_ids"] = values

    async def handle_frame(self, data: dict[str, Any]) -> None:
        """Dispatch one incoming WebSocket frame.

        A ``stop`` cancels the running turn; any other frame starts a new turn as
        a cancellable background task. Clients serialize turns, so a frame that
        arrives while a turn is running is ignored.
        """
        msg_type = data.get("type")

        if msg_type == "stop":
            await self._cancel_turn()
            return

        # A frame carrying a `type` this session does not implement is a control
        # frame, not a prompt — the shared frontend hook emits `resume` and
        # `ask_user_response` regardless of which framework is generated. Falling
        # through would start a turn with an empty message and answer the user
        # with "Empty message".
        if msg_type is not None and msg_type not in self._HANDLED_FRAME_TYPES:
            logger.debug("Ignoring unsupported control frame: %s", msg_type)
            return

        if self._turn_task is not None and not self._turn_task.done():
            logger.warning("Ignoring message received while a turn is already in progress")
            return
        task = asyncio.create_task(self._run_turn(data))
        self._turn_task = task
        task.add_done_callback(self._on_turn_done)

    def _on_turn_done(self, task: asyncio.Task[None]) -> None:
        """Clear the turn slot and surface unexpected crashes."""
        if self._turn_task is task:
            self._turn_task = None
        if not task.cancelled():
            exc = task.exception()
            if isinstance(exc, WebSocketDisconnect):
                logger.info("Client disconnected during agent turn")
            elif exc is not None:
                logger.error("Agent turn task crashed", exc_info=exc)

    async def _run_turn(self, data: dict[str, Any]) -> None:
        """Run one turn, emitting a terminal ``complete`` even when stopped."""
        try:
            await self.process_message(data)
        except asyncio.CancelledError:
            await send_event(
                self.websocket,
                "complete",
                {
                    "conversation_id": self.current_conversation_id,
                    "stopped": True,
                },
            )
            raise

    async def _cancel_turn(self) -> None:
        """Cancel the in-flight turn task and wait for it to unwind."""
        task = self._turn_task
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def shutdown(self) -> None:
        """Cancel any in-flight turn."""
        await self._cancel_turn()

    async def process_message(self, data: dict[str, Any]) -> None:
        """Process one user turn: persist input, run the agent, stream events, persist output."""
        user_message = data.get("message", "")
        file_ids = data.get("file_ids", [])

        if not user_message and not file_ids:
            await send_event(self.websocket, "error", {"message": "Empty message"})
            return
        try:
            self.current_conversation_id, newly_created, organization_id = await persist_user_turn(
                self.user,
                user_message,
                file_ids,
                requested_conversation_id=data.get("conversation_id"),
                current_conversation_id=self.current_conversation_id,
            )
        except (NotFoundError, AuthorizationError) as e:
            # A conversation this user may not write to: refuse the turn, so
            # nothing - the prompt or the agent's reply - lands in it.
            await send_event(self.websocket, "error", {"message": e.message})
            return
        await self._bind_active_kb_ids(
            override=data.get("active_knowledge_base_ids"),
            persist=newly_created,
        )

        if newly_created and self.current_conversation_id:
            await send_event(
                self.websocket,
                "conversation_created",
                {"conversation_id": self.current_conversation_id},
            )

        await send_event(self.websocket, "user_prompt", {"content": user_message})

        try:
            assistant = get_agent(
                model_name=data.get("model"),
                thinking_effort=data.get("thinking_effort"),
            )
            collected_tool_calls: list[dict[str, Any]] = []
            final_output = await self._stream_agent_response(
                assistant, user_message, collected_tool_calls
            )

            if final_output:
                self.conversation_history.append({"role": "user", "content": user_message})
                self.conversation_history.append({"role": "assistant", "content": final_output})
            assistant_msg_id: str | None = None
            if self.current_conversation_id and final_output:
                assistant_msg_id = await persist_assistant_turn(
                    self.current_conversation_id,
                    final_output,
                    getattr(assistant, "model_name", None),
                    collected_tool_calls,
                    citations=getattr(self, "_last_citations", None),
                )

            if assistant_msg_id:
                await send_event(
                    self.websocket,
                    "message_saved",
                    {
                        "message_id": assistant_msg_id,
                        "conversation_id": self.current_conversation_id,
                    },
                )

            await send_event(
                self.websocket,
                "complete",
                {"conversation_id": self.current_conversation_id},
            )
        except WebSocketDisconnect:
            raise
        except Exception as e:
            logger.exception("Error processing agent request")
            await send_event(self.websocket, "error", {"message": str(e)})

    async def _stream_agent_response(
        self,
        assistant: Any,
        user_message: str,
        collected_tool_calls: list[dict[str, Any]],
    ) -> str:
        """Run the LangGraph agent stream and forward all events; return accumulated text."""
        final_output = ""
        seen_tool_call_ids: set[str] = set()
        pending: dict[str, dict[str, Any]] = {}
        # Sum usage_metadata across the turn's model calls. We add only the
        # usage dicts (via add_usage), never whole chunks — merging full
        # AIMessageChunks via `+` crashes on scalar additional_kwargs like the
        # OpenAI Responses API's float ``created_at``.
        self._last_usage_metadata = None
        # 文本先缓冲、过完守卫再推：text_delta 一旦发出就收不回来。
        self._suppress_text_delta = True
        state_messages: list[Any] = []
        # Per-turn flag: did we already stream reasoning from token chunks?
        # If not, _stream_update_event falls back to the final message's
        # reasoning so thinking is shown for providers that don't stream it.
        self._thinking_streamed = False

        await send_event(self.websocket, "model_request_start", {})

        async for stream_mode, data in assistant.stream(
            user_message,
            history=self.conversation_history,
            context=self.context,
            thread_id=self.current_conversation_id or "default",
        ):
            if stream_mode == "messages":
                chunk, _metadata = data
                if isinstance(chunk, AIMessageChunk):
                    if chunk.usage_metadata:
                        self._last_usage_metadata = (
                            chunk.usage_metadata
                            if self._last_usage_metadata is None
                            else add_usage(self._last_usage_metadata, chunk.usage_metadata)
                        )
                    final_output += await self._stream_message_chunk(chunk)
            elif stream_mode == "values":
                if isinstance(data, dict) and data.get("messages"):
                    state_messages = data["messages"]
            elif stream_mode == "updates":
                await self._stream_update_event(
                    data, seen_tool_call_ids, pending, collected_tool_calls
                )

        self._suppress_text_delta = False

        # 定稿过一遍与评测同一套守卫，再把结果推给前端。
        if final_output and not state_messages:
            logger.warning("stream guard: values stream produced no messages")
        guard_meta: dict[str, Any] = {}
        try:
            guarded, guard_meta = await assistant.guard_output(
                final_output, state_messages, user_message, self.context
            )
        except Exception:
            logger.exception("Post-stream guard failed; falling back to raw output")
            guarded = final_output
        if guarded != final_output:
            logger.warning(
                "stream guard rewrote answer: %d -> %d chars",
                len(final_output),
                len(guarded),
            )
        final_output = guarded
        await self._emit_text(final_output)
        # citations: 编号 -> 文件名 + 片段正文，前端据此把 [n] 渲染成可点；
        # 列表为空（拒答、无检索）时前端保持纯文本。
        await send_event(
            self.websocket,
            "final_result",
            {
                "output": final_output,
                "citations": guard_meta.get("citations") or [],
            },
        )
        # 同一份映射随消息落库：刷新页面后历史消息的 [n] 仍可点。
        self._last_citations: list[dict[str, Any]] = guard_meta.get("citations") or []
        return final_output

    async def _emit_text(self, text: str, size: int = 24) -> None:
        """校验后的定稿按小块推给前端，前端仍按增量渲染。"""
        for i in range(0, len(text), size):
            await send_event(self.websocket, "text_delta", {"content": text[i : i + size]})
            await asyncio.sleep(0)

    @staticmethod
    def _extract_reasoning(message: Any) -> str:
        """Pull reasoning/thinking text from a LangChain message or chunk.

        Covers three shapes:
          * Anthropic extended thinking — ``{"type":"thinking","thinking":"..."}``
          * OpenAI Responses API — ``{"type":"reasoning","summary":[{"type":"summary_text","text":"..."}]}``
          * Legacy providers — ``additional_kwargs.reasoning_content`` (string)
        """
        out = ""
        content = getattr(message, "content", None)
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "thinking":
                    out += block.get("thinking", "") or ""
                elif btype == "reasoning":
                    for summary in block.get("summary", []) or []:
                        if isinstance(summary, dict) and summary.get("type") == "summary_text":
                            out += summary.get("text", "") or ""
        legacy = (getattr(message, "additional_kwargs", None) or {}).get("reasoning_content")
        if isinstance(legacy, str):
            out += legacy
        return out

    async def _stream_message_chunk(self, chunk: AIMessageChunk) -> str:
        """Emit text + reasoning deltas from a streaming chunk.

        Tool calls are intentionally NOT emitted here. Streamed
        ``tool_call_chunks`` carry only partial JSON-string argument
        fragments, not a usable args dict — emitting from here produced
        ``tool_call`` events with empty ``args`` (and, because they were
        deduped against the same id set, suppressed the complete event).
        The canonical tool call, with full args, is emitted from the
        ``updates`` stream in ``_stream_update_event``.
        """
        text_content = ""
        if chunk.content:
            if isinstance(chunk.content, str):
                text_content = chunk.content
            elif isinstance(chunk.content, list):
                for block in chunk.content:
                    if isinstance(block, str):
                        text_content += block
                    elif isinstance(block, dict) and block.get("type") == "text":
                        text_content += block.get("text", "")
            if text_content and not getattr(self, "_suppress_text_delta", False):
                await send_event(self.websocket, "text_delta", {"content": text_content})

        reasoning_content = self._extract_reasoning(chunk)
        if reasoning_content:
            self._thinking_streamed = True
            await send_event(self.websocket, "thinking_delta", {"content": reasoning_content})
        return text_content

    async def _stream_update_event(
        self,
        update_data: dict[str, Any],
        seen_tool_call_ids: set[str],
        pending: dict[str, dict[str, Any]],
        collected_tool_calls: list[dict[str, Any]],
    ) -> None:
        """Process LangGraph ``updates`` events — the source of truth for tools.

        Tool calls here carry the complete name + parsed ``args`` from
        ``AIMessage.tool_calls`` (unlike the partial streamed chunks). Also
        emits a reasoning fallback for providers that attach the chain of
        thought to the final message instead of streaming it.
        """
        for node_name, update in update_data.items():
            if node_name == "tools":
                for msg in update.get("messages", []):
                    if isinstance(msg, ToolMessage):
                        tc = pending.get(msg.tool_call_id)
                        if tc is not None:
                            tc["result"] = str(msg.content)
                        await send_event(
                            self.websocket,
                            "tool_result",
                            {"tool_call_id": msg.tool_call_id, "content": msg.content},
                        )
            elif node_name == "agent":
                for msg in update.get("messages", []):
                    if not isinstance(msg, AIMessage):
                        continue
                    if not self._thinking_streamed:
                        reasoning = self._extract_reasoning(msg)
                        if reasoning:
                            self._thinking_streamed = True
                            await send_event(
                                self.websocket,
                                "thinking_delta",
                                {"content": reasoning},
                            )
                    for tc_in in msg.tool_calls or []:
                        tc_id = tc_in.get("id", "")
                        if not tc_id:
                            continue
                        tc = {
                            "tool_call_id": tc_id,
                            "tool_name": tc_in.get("name", ""),
                            "args": tc_in.get("args", {}),
                        }
                        pending[tc_id] = tc
                        collected_tool_calls.append(tc)
                        if tc_id not in seen_tool_call_ids:
                            seen_tool_call_ids.add(tc_id)
                            await send_event(self.websocket, "tool_call", tc)
