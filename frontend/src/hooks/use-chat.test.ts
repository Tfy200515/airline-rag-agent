import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { SLOW_HINT_MS, TURN_DEADLINE_MS, useChat } from "./use-chat";
import { useAuthStore, useChatStore } from "@/stores";

/**
 * 看门狗的用例。
 *
 * 只测「前端等不到帧时会不会自己收口」这一段——后端的 180 秒超时与 error 帧
 * 在 python 测试里覆盖，这里用一个假的 WebSocket 把后端彻底摘掉：
 * 一帧都不给，看界面状态是否还能从「生成中」里出来。
 *
 * 为什么不用 `vi.mock("./use-websocket")`：模块 mock 匹配的是说明符字符串，
 * 换运行时时容易静默不生效——那样帧根本进不了 hook，用例会以「状态没翻转」
 * 的样子失败，看起来像代码坏了。这里改成替换全局 `WebSocket`，走真实的
 * useWebSocket 连接逻辑，帧从替身对象直接递进去。
 */
class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readyState: number = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
  }

  /** 握手成功：hook 的 isConnected 变 true */
  openUp() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }
}

function currentSocket(): FakeWebSocket {
  const ws = FakeWebSocket.instances[0];
  if (!ws) throw new Error("没有建立 WebSocket：连接 effect 没跑到");
  return ws;
}

/** 模拟后端推来一帧 */
function pushFrame(type: string, data: Record<string, unknown> = {}) {
  const ws = currentSocket();
  expect(typeof ws.onmessage).toBe("function");
  act(() => {
    ws.onmessage?.({ data: JSON.stringify({ type, data }) } as MessageEvent);
  });
}

function sentFrames(): string[] {
  return currentSocket().sent;
}

function assistantTexts(): string[] {
  return useChatStore
    .getState()
    .messages.filter((m) => m.role === "assistant")
    .map((m) => m.content);
}

/** 挂载并完成握手，返回可直接用的 hook 结果 */
async function mountChat() {
  const rendered = renderHook(() => useChat({}));
  await act(async () => {
    currentSocket().openUp();
  });
  expect(rendered.result.current.isConnected).toBe(true);
  return rendered;
}

describe("useChat 看门狗", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket);
    useChatStore.setState({ messages: [] });
    useAuthStore.setState({ accessToken: "test-token" });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("静默 60 秒给提示，收到帧后提示自己撤掉", async () => {
    const { result } = await mountChat();

    act(() => result.current.sendMessage("行李额度是多少"));
    expect(result.current.isProcessing).toBe(true);
    expect(result.current.isWaitingLong).toBe(false);

    act(() => void vi.advanceTimersByTime(SLOW_HINT_MS + 1000));
    expect(result.current.isWaitingLong).toBe(true);

    // 后端只是慢，不是死了：来一帧就说明还在动，提示应当撤掉
    pushFrame("model_request_start");
    act(() => void vi.advanceTimersByTime(2000));
    expect(result.current.isWaitingLong).toBe(false);
    expect(result.current.isProcessing).toBe(true);
  });

  it("整轮满 200 秒自己收口：复位生成状态、补一条说明、给后端发 stop", async () => {
    const { result } = await mountChat();

    act(() => result.current.sendMessage("行李额度是多少"));
    act(() => void vi.advanceTimersByTime(TURN_DEADLINE_MS + 2000));

    expect(result.current.isProcessing).toBe(false);
    expect(result.current.isWaitingLong).toBe(false);
    expect(assistantTexts().some((text) => text.includes("等待超时"))).toBe(true);
    expect(sentFrames().some((frame) => frame.includes('"stop"'))).toBe(true);
  });

  it("已经写出半截内容时超时：保留原文并追加提示，不清空", async () => {
    const { result } = await mountChat();

    act(() => result.current.sendMessage("行李额度是多少"));
    pushFrame("model_request_start");
    pushFrame("text_delta", { index: 0, content: "经济舱免费托运 20 公斤" });

    act(() => void vi.advanceTimersByTime(TURN_DEADLINE_MS + 2000));

    const last = assistantTexts().at(-1) ?? "";
    expect(last).toContain("经济舱免费托运 20 公斤");
    expect(last).toContain("等待超时");
    expect(result.current.isProcessing).toBe(false);
  });

  it("后端正常发来 complete 时不触发兜底", async () => {
    const { result } = await mountChat();

    act(() => result.current.sendMessage("行李额度是多少"));
    pushFrame("model_request_start");
    pushFrame("text_delta", { index: 0, content: "20 公斤" });
    pushFrame("complete", { conversation_id: "c1" });

    expect(result.current.isProcessing).toBe(false);

    act(() => void vi.advanceTimersByTime(TURN_DEADLINE_MS + 2000));
    expect(assistantTexts().some((text) => text.includes("等待超时"))).toBe(false);
    // 正常结束不该往后端补发 stop
    expect(sentFrames().some((frame) => frame.includes('"stop"'))).toBe(false);
  });
});
