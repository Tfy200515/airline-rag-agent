import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { ChatInput } from "./chat-input";

/**
 * 提示行要真的落在输入框上面，而不是只加了个没人用的 prop。
 */
describe("ChatInput 的等待提示", () => {
  it("slowHint 为真时显示一行状态提示", () => {
    render(<ChatInput onSend={vi.fn()} isProcessing slowHint />);
    const hint = screen.getByRole("status");
    expect(hint.textContent).toContain("Still waiting for the model");
  });

  it("没有慢提示时不显示这行字", () => {
    render(<ChatInput onSend={vi.fn()} isProcessing />);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
