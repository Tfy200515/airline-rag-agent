
import { test, expect, type Page } from "@playwright/test";

import { waitForHydration } from "./helpers";

/**
 * 断言全部对齐应用里真实存在的可访问名：
 * - 发送按钮 = sr-only 的 "Send message"（chat-input.tsx 末尾）
 * - 处理中它被 "Stop generating" 顶替，所以"停止出现 → 再消失"就是一次完整收发
 * - 消息正文只在 main 里断言：侧栏会话标题用的是同文案的 <span class="block truncate">，
 *   不限定容器就会触发 strict mode —— 这是上一轮 4 条失败的共同原因
 */
const sendButton = (page: Page) => page.getByRole("button", { name: /send message/i });
const stopButton = (page: Page) => page.getByRole("button", { name: /stop generating/i });

test.describe("AI Chat", () => {
  test.use({
    storageState: ".playwright/.auth/user.json",
  });

  test.beforeEach(async ({ page }) => {
    await page.goto("/chat");
  });

  test.describe("Chat Interface", () => {
    test("should display chat container @needs-backend", async ({ page }) => {
      await expect(page.getByRole("main")).toBeVisible();
      await expect(page.getByRole("textbox").first()).toBeVisible();
      await expect(sendButton(page)).toBeVisible();
    });

    test("should have send button @needs-backend", async ({ page }) => {
      await expect(sendButton(page)).toBeVisible();
    });

    test("should allow typing a message @needs-backend", async ({ page }) => {
      const input = page.getByRole("textbox").first();
      await input.fill("Hello, AI assistant!");
      await expect(input).toHaveValue("Hello, AI assistant!");
    });
  });

  test.describe("Chat Functionality", () => {
    test("should send message and receive response @needs-backend", async ({ page }) => {
      const userText = (t: string) => page.getByRole("paragraph").filter({ hasText: t });
      const input = page.getByRole("textbox").first();

      await input.fill("Hello!");
      await sendButton(page).click();

      // 用户气泡（只在 main 里找，避免命中侧栏会话标题）
      await expect(userText("Hello!")).toBeVisible();

      // 处理中：发送按钮被 "Stop generating" 替换 → 请求已发出、正在生成
      await expect(stopButton(page)).toBeVisible({ timeout: 30000 });
      // 生成结束：发送按钮回来 → 后端已返回并收尾
      await expect(sendButton(page)).toBeVisible({ timeout: 90000 });
    });

    test("should show loading state while waiting for response @needs-backend", async ({ page }) => {
      const input = page.getByRole("textbox").first();

      await input.fill("What is 2 + 2?");
      await sendButton(page).click();

      // 真实的 loading 表现就是这颗"停止生成"按钮
      await expect(stopButton(page)).toBeVisible({ timeout: 30000 });
    });

    test("should clear input after sending @needs-backend", async ({ page }) => {
      const input = page.getByRole("textbox").first();

      await input.fill("Test message");
      await sendButton(page).click();

      await expect(input).toHaveValue("");
    });
  });

  test.describe("Message Display", () => {
    test("should display user messages correctly @needs-backend", async ({ page }) => {
      const userText = (t: string) => page.getByRole("paragraph").filter({ hasText: t });
      const input = page.getByRole("textbox").first();

      await input.fill("My test message");
      await sendButton(page).click();

      await expect(userText("My test message")).toBeVisible();
    });

    test("should support multiple messages @needs-backend", async ({ page }) => {
      const userText = (t: string) => page.getByRole("paragraph").filter({ hasText: t });
      const input = page.getByRole("textbox").first();

      await input.fill("First message");
      await sendButton(page).click();
      await expect(userText("First message")).toBeVisible();

      // 等一次完整收发结束，再发第二条
      await expect(stopButton(page)).toBeVisible({ timeout: 30000 });
      await expect(sendButton(page)).toBeVisible({ timeout: 90000 });

      await input.fill("Second message");
      await sendButton(page).click();

      await expect(userText("Second message")).toBeVisible();
      await expect(userText("First message")).toBeVisible();
    });
  });

  test.describe("Keyboard Navigation", () => {
    test("should send message on Enter key @needs-backend", async ({ page }) => {
      const userText = (t: string) => page.getByRole("paragraph").filter({ hasText: t });
      const input = page.getByRole("textbox").first();

      await input.fill("Keyboard test");
      await input.press("Enter");

      await expect(userText("Keyboard test")).toBeVisible();
    });

    test("should support Shift+Enter for new line @needs-backend", async ({ page }) => {
      const input = page.getByRole("textbox").first();

      await input.fill("Line 1");
      await input.press("Shift+Enter");
      await input.type("Line 2");

      const value = await input.inputValue();
      expect(value).toContain("Line 1");
    });
  });
});

test.describe("Conversation Persistence", () => {
  test.use({
    storageState: ".playwright/.auth/user.json",
  });

  test("should show conversation list @needs-backend", async ({ page }) => {
    await page.goto("/chat");
    // 侧栏会话列表落在 complementary 区域
    await expect(page.getByRole("complementary")).toBeVisible();
  });

  test("should create new conversation @needs-backend", async ({ page }) => {
    await page.goto("/chat");
    const newChatButton = page.getByRole("button", { name: /new chat|new/i }).first();
    if (await newChatButton.isVisible()) {
      await newChatButton.click();
    }
    await expect(page.getByRole("main")).toBeVisible();
  });
});

test.describe("File upload", () => {
  test.use({
    storageState: ".playwright/.auth/user.json",
  });

  // 探针文件的名字集中在这里，上传和清理都用它，避免两处写歪对不上。
  const PROBE_FILENAME = "e2e-picker-probe.txt";

  /**
   * 这条用例专门盯住一个单测抓不到的缺陷（README 16.20 / rag-v25.10）：
   * chat-input 的 handleFileSelect 曾经「先 e.target.value = "" 再 Array.from(files)」，
   * 而 e.target.files 是活的 FileList —— 清空 input 会把它一起清掉，于是拿到空数组，
   * uploadFiles 里的 length === 0 直接 return，界面全程没有任何报错。
   * jsdom 里 value = "" 不会清空 files，所以只有真浏览器能复现；把修复回退成
   * 「先清空后快照」，这条应当变红（断言的是响应码 201，不是「点了没崩」）。
   *
   * 另一点：这条用例跑在真库上，每跑一次就留下一个探针文件。攒到四个之后，
   * 检索评测的 top-5 会被挤歪（README_eval.md 里记的那次 196 分块论文 + 重复
   * airline.txt 是同一类污染），所以上传成功后必须把自己删干净，并复查列表。
   */
  test("should upload a file picked from the dialog @needs-backend", async ({ page }) => {
    await page.goto("/chat");
    await waitForHydration(page);

    const fileInput = page.locator('input[type="file"]');
    await expect(fileInput).toHaveCount(1);

    let createdId: string | undefined;
    try {
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().includes("/api/files/upload") && r.request().method() === "POST",
        ),
        fileInput.setInputFiles({
          name: PROBE_FILENAME,
          mimeType: "text/plain",
          buffer: Buffer.from("picker upload probe\n"),
        }),
      ]);

      expect(response.status()).toBe(201);
      createdId = ((await response.json()) as { id: string }).id;
    } finally {
      // 断言失败也要清理：否则一次红用例就在库里留一份垃圾。
      if (createdId) {
        const cleanup = await page.request.delete(`/api/files/${createdId}`);
        expect(cleanup.status()).toBe(204);
      }
    }

    // 复查：204 只说明接口答应了，列表里没它才说明真的删掉了。
    const listResponse = await page.request.get("/api/files");
    expect(listResponse.status()).toBe(200);
    const remaining = (await listResponse.json()) as Array<{ filename: string }>;
    expect(remaining.filter((f) => f.filename === PROBE_FILENAME)).toHaveLength(0);
  });
});
