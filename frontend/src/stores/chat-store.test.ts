import { beforeEach, describe, expect, it } from "vitest";
import { useChatStore } from "./chat-store";
import type { ChatMessage, ToolCall } from "@/types";

/**
 * chat-store 是流式渲染的唯一真相来源：后端把一段答案切成几十个 delta 推过来，
 * 这里决定「合并成一个气泡」还是「切成几十个气泡」，也决定工具调用与文字的相对顺序。
 * 聊天页出现过的「答案卡住不刷新 / 文字被切碎」这类现象，根都在这个合并规则上。
 */

function newMessage(id = "m1", extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id, role: "assistant", content: "", timestamp: new Date(), parts: [], ...extra };
}

function toolCall(id: string, name: string, status: ToolCall["status"] = "running"): ToolCall {
  return { id, name, args: {}, status };
}

function get(id = "m1"): ChatMessage {
  const msg = useChatStore.getState().messages.find((m) => m.id === id);
  if (!msg) throw new Error(`message ${id} not in store`);
  return msg;
}

describe("chat-store 流式合并", () => {
  beforeEach(() => {
    useChatStore.setState({ messages: [], isStreaming: false });
  });

  it("连续 text delta 并进同一个 part，而不是一个 delta 一个气泡", () => {
    useChatStore.getState().addMessage(newMessage());
    for (const t of ["行李", "额度为", " 23kg"]) {
      useChatStore.getState().appendTextDelta("m1", t);
    }

    const msg = get();
    expect(msg.parts).toHaveLength(1); // 三段增量 → 一个 part
    expect(msg.parts?.[0]?.type).toBe("text");
    expect(msg.parts?.[0]?.content).toBe("行李额度为 23kg");
    expect(msg.content).toBe("行李额度为 23kg"); // 扁平聚合同步
  });

  it("text → thinking → text 交错时保持三段、顺序即到达顺序（不会并成一段）", () => {
    useChatStore.getState().addMessage(newMessage());
    const s = useChatStore.getState();
    s.appendTextDelta("m1", "先说结论");
    s.appendThinkingDelta("m1", "再想一下");
    s.appendThinkingDelta("m1", "，继续想");
    s.appendTextDelta("m1", " 补充说明");

    const msg = get();
    expect(msg.parts?.map((p) => p.type)).toEqual(["text", "thinking", "text"]);
    expect(msg.parts?.[1]?.content).toBe("再想一下，继续想"); // thinking 自己会合并
    expect(msg.parts?.[2]?.content).toBe(" 补充说明"); // 不能并回第一段
    expect(msg.thinking).toBe("再想一下，继续想");
  });

  it("工具调用之后的文字另起一段，不会并进 tool part", () => {
    useChatStore.getState().addMessage(newMessage());
    const s = useChatStore.getState();
    s.appendTextDelta("m1", "我查一下");
    s.addToolCallPart("m1", toolCall("t1", "search_documents"));
    s.appendTextDelta("m1", "查到了");

    const msg = get();
    expect(msg.parts?.map((p) => p.type)).toEqual(["text", "tool", "text"]);
    expect(msg.parts?.[1]?.toolCall?.id).toBe("t1");
    expect(msg.toolCalls?.map((t) => t.id)).toEqual(["t1"]);
  });

  it("updateToolCallPart 只改指定 id，且 part 与扁平 toolCalls 两处同步", () => {
    useChatStore.getState().addMessage(newMessage());
    const s = useChatStore.getState();
    s.addToolCallPart("m1", toolCall("t1", "a"));
    s.addToolCallPart("m1", toolCall("t2", "b"));
    s.updateToolCallPart("m1", "t2", { status: "completed" });

    const msg = get();
    const part = msg.parts?.find((p) => p.type === "tool" && p.toolCall?.id === "t2");
    expect(part?.toolCall?.status).toBe("completed");
    expect(msg.toolCalls?.find((t) => t.id === "t1")?.status).toBe("running"); // 另一个没被动到
    expect(msg.toolCalls?.find((t) => t.id === "t2")?.status).toBe("completed");
  });

  // 真实调用点：use-chat.ts:113 —— 后端新建会话后，把所有还没有 conversationId 的消息补上。
  it("updateMessagesWhere 只动命中谓词的消息（补 conversationId 的真实用法）", () => {
    useChatStore.setState({
      messages: [
        newMessage("m1"),
        newMessage("m2"),
        newMessage("m3", { conversationId: "existing" }),
      ],
    });

    useChatStore.getState().updateMessagesWhere(
      (m) => !m.conversationId,
      (m) => ({ ...m, conversationId: "conv-new" }),
    );

    expect(useChatStore.getState().messages.map((m) => m.conversationId)).toEqual([
      "conv-new",
      "conv-new",
      "existing", // 已有会话的消息不能被覆盖
    ]);
  });

  it("每次新建 part 的 id 互不相同（否则 React 列表复用会串行）", () => {
    useChatStore.getState().addMessage(newMessage());
    const s = useChatStore.getState();
    s.appendTextDelta("m1", "a");
    s.addToolCallPart("m1", toolCall("t1", "a"));
    s.appendTextDelta("m1", "b");

    const ids = (get().parts ?? []).map((p) => p.id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(3);
  });

  it("clearMessages 清空消息，之后仍可继续 addMessage", () => {
    useChatStore.getState().addMessage(newMessage());
    useChatStore.getState().clearMessages();
    expect(useChatStore.getState().messages).toEqual([]);

    useChatStore.getState().addMessage(newMessage("m2"));
    expect(useChatStore.getState().messages.map((m) => m.id)).toEqual(["m2"]);
  });
});
