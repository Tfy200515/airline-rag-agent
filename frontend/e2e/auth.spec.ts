import { test, expect } from "@playwright/test";

import { dismissCookieBanner, waitForHydration } from "./helpers";

/**
 * 断言全部对齐真实界面：默认 locale 是 en，按钮写 "Login"，字段是 HTML 原生 required。
 * 标 `@needs-backend` 的用例需要跑起来的后端（凭据校验、会话、账号菜单），
 * CI 只跑不带这个标记的那批。
 */
test.beforeEach(async ({ page }) => {
  await dismissCookieBanner(page);
});

test.describe("Authentication", () => {
  test.describe("Login Page", () => {
    test("should display login form", async ({ page }) => {
      await page.goto("/login");
      await dismissCookieBanner(page);

      await expect(page.getByRole("button", { name: /log\s*in/i })).toBeVisible();
      await expect(page.getByLabel(/email/i)).toBeVisible();
      await expect(page.getByLabel(/^password$/i)).toBeVisible();
    });

    test("should block empty submit with native validation", async ({ page }) => {
      await page.goto("/login");
      await dismissCookieBanner(page);

      // 表单用 HTML 原生 required，不弹自定义文案——
      // 所以要断言「浏览器拦住了提交」，而不是某句话出现了。
      await page.getByRole("button", { name: /log\s*in/i }).click();
      await expect(page.getByLabel(/email/i)).toHaveJSProperty("validity.valid", false);
      await expect(page.getByLabel(/^password$/i)).toHaveJSProperty("validity.valid", false);
    });

    test("should show error for invalid credentials @needs-backend", async ({ page }) => {
      await page.goto("/login");
      await dismissCookieBanner(page);

      await waitForHydration(page);
      await page.getByLabel(/email/i).fill("invalid@example.com");
      await page.getByLabel(/^password$/i).fill("wrongpassword");
      await page.getByRole("button", { name: /log\s*in/i }).click();

      // 同一句错误会同时出现在表单内和 toast 里，取第一个，避免 strict mode。
      await expect(page.getByText(/invalid email or password|failed|error/i).first()).toBeVisible({
        timeout: 15000,
      });
    });
  });

  test.describe("Login Flow", () => {
    // setup 为了稳定改走接口登录，表单这条路必须单独验一次，
    // 否则「登录表单能不能用」就没有任何用例覆盖了。
    test("should log in through the form @needs-backend", async ({ page }) => {
      await page.goto("/login");
      await dismissCookieBanner(page);
      await waitForHydration(page);

      await page.getByLabel(/email/i).fill(process.env.TEST_USER_EMAIL || "admin@example.com");
      await page.getByLabel(/^password$/i).fill(process.env.TEST_USER_PASSWORD || "admin123");
      await page.getByRole("button", { name: /log\s*in/i }).click();

      await expect(page).toHaveURL(/chat|dashboard/, { timeout: 20000 });
    });
  });

  test.describe("Registration Page", () => {
    test("should display registration form", async ({ page }) => {
      await page.goto("/register");
      await dismissCookieBanner(page);

      await expect(page.getByLabel(/email/i)).toBeVisible();
      await expect(page.getByLabel(/^password$/i)).toBeVisible();
      await expect(page.getByLabel(/confirm/i)).toBeVisible();
      await expect(page.getByRole("button", { name: /register|sign\s*up|create/i })).toBeVisible();
    });

    test("should require the confirm password field", async ({ page }) => {
      await page.goto("/register");
      await dismissCookieBanner(page);

      await page.getByLabel(/email/i).fill("newuser@example.com");
      await page.getByLabel(/^password$/i).fill("weak");
      await page.getByRole("button", { name: /register|sign\s*up|create/i }).click();

      await expect(page.getByLabel(/confirm/i)).toHaveJSProperty("validity.valid", false);
    });

    test("should have link to login", async ({ page }) => {
      await page.goto("/register");
      await dismissCookieBanner(page);

      await expect(page.getByRole("link", { name: /log\s*in/i })).toBeVisible();
    });
  });

  test.describe("Authenticated User", () => {
    // 这三条是"登录后"的行为，必须带上 setup 落盘的会话，否则一律被踢回 /login。
    test.use({ storageState: ".playwright/.auth/user.json" });

    test("should land on chat or dashboard @needs-backend", async ({ page }) => {
      await page.goto("/chat");
      await dismissCookieBanner(page);

      // 非管理员登录后进 /chat，管理员进 /dashboard（use-auth.ts:129）；
      // 根路径 "/" 是落地页、不重定向，所以从 /chat 验。
      await expect(page).toHaveURL(/chat|dashboard/);
      await expect(page.getByRole("textbox").first()).toBeVisible();
    });

    test("should show account menu @needs-backend", async ({ page }) => {
      // 从 /chat 断言：这条用例同时验证"会话有效"和"header 渲染出来"，
      // 先确认 main 出现，失败时能分清是页面没起来还是按钮没名字。
      await page.goto("/chat");
      await dismissCookieBanner(page);
      await expect(page.getByRole("main")).toBeVisible({ timeout: 15000 });

      // header 的头像按钮原本没有可访问名，屏幕阅读器读不出来；
      // 已补 aria-label="Account menu"，这里按可访问名断言。
      await expect(page.getByRole("button", { name: /account menu/i })).toBeVisible();
    });
  });
});
