import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useWebSocket } from "./use-websocket";

/**
 * 最小 WebSocket 替身：只实现 hook 用到的部分，好精确控制关闭码与时机。
 * 真实实现依赖服务端，无法在单测里制造「4001 鉴权关闭」「1006 断网」这些分支。
 */
class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readonly url: string;
  readonly protocols?: string[];
  readyState: number = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(url: string, protocols?: string[]) {
    this.url = url;
    this.protocols = protocols;
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
  }

  /** 握手成功 */
  openUp() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  /** 服务端/网络侧断开，透传关闭码 */
  drop(code: number) {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code } as CloseEvent);
  }
}

/**
 * tsconfig 开了 noUncheckedIndexedAccess，`instances[n]` 的类型是
 * `FakeWebSocket | undefined`；这里显式断言，避免每处都写 `!`。
 */
function socketAt(index: number): FakeWebSocket {
  const ws = FakeWebSocket.instances[index];
  if (!ws) throw new Error(`expected a socket at index ${index}, got none`);
  return ws;
}

describe("useWebSocket", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", FakeWebSocket);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("鉴权类关闭码（4001）不重连：重试同一个 socket 不会自愈，只会反复打服务端", () => {
    const onClose = vi.fn();
    const { result } = renderHook(() =>
      useWebSocket({ url: "ws://test/agent", reconnectInterval: 100, onClose }),
    );

    act(() => result.current.connect());
    act(() => socketAt(0).openUp());
    expect(result.current.isConnected).toBe(true);

    act(() => socketAt(0).drop(4001));
    expect(result.current.isConnected).toBe(false);
    expect(onClose).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(5000);
    });
    // 消费方仍然收到「断了」的通知，但 hook 自己不发起重连。
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("可恢复的关闭码（1006）按指数退避重连：间隔 100ms → 200ms，而不是固定间隔猛冲", () => {
    const { result } = renderHook(() =>
      useWebSocket({ url: "ws://test/agent", reconnectInterval: 100, maxReconnectAttempts: 5 }),
    );

    act(() => result.current.connect());
    act(() => socketAt(0).openUp());

    act(() => socketAt(0).drop(1006));
    act(() => {
      vi.advanceTimersByTime(99);
    });
    expect(FakeWebSocket.instances).toHaveLength(1); // 尚未到点
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(FakeWebSocket.instances).toHaveLength(2); // 第 1 次重连：100ms

    act(() => socketAt(1).drop(1006));
    act(() => {
      vi.advanceTimersByTime(199);
    });
    expect(FakeWebSocket.instances).toHaveLength(2); // 第 2 次要等 200ms
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("打满 maxReconnectAttempts 后停止重连，不会无限空转", () => {
    const { result } = renderHook(() =>
      useWebSocket({ url: "ws://test/agent", reconnectInterval: 10, maxReconnectAttempts: 2 }),
    );

    act(() => result.current.connect());
    act(() => socketAt(0).openUp());

    act(() => socketAt(0).drop(1006));
    act(() => {
      vi.advanceTimersByTime(10);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    act(() => socketAt(1).drop(1006));
    act(() => {
      vi.advanceTimersByTime(20);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);

    act(() => socketAt(2).drop(1006));
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(FakeWebSocket.instances).toHaveLength(3); // 初始 + 2 次上限，到此为止
  });

  it("主动 disconnect() 不触发 onClose、也不重连（换 token / 卸载都属于这一类）", () => {
    const onClose = vi.fn();
    const { result } = renderHook(() => useWebSocket({ url: "ws://test/agent", onClose }));

    act(() => result.current.connect());
    act(() => socketAt(0).openUp());

    act(() => result.current.disconnect());
    act(() => {
      vi.advanceTimersByTime(150); // disconnect 是延迟关闭，给重挂载留反悔窗口
    });
    act(() => {
      vi.advanceTimersByTime(5000);
    });

    expect(onClose).not.toHaveBeenCalled();
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(socketAt(0).onclose).toBeNull(); // 拆除前先摘 handler
  });

  it("未断开时 send 走 JSON 序列化，断线后静默丢弃（不抛错）", () => {
    const { result } = renderHook(() => useWebSocket({ url: "ws://test/agent" }));

    act(() => result.current.connect());
    act(() => socketAt(0).openUp());

    act(() => result.current.sendMessage({ type: "chat", content: "hi" }));
    expect(socketAt(0).sent).toEqual(['{"type":"chat","content":"hi"}']);

    act(() => socketAt(0).drop(1000));
    expect(() => act(() => result.current.sendMessage({ type: "chat" }))).not.toThrow();
    expect(socketAt(0).sent).toHaveLength(1);
  });
});
