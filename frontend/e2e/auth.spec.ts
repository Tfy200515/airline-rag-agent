import { test, expect } from "@playwright/test";

import { dismissCookieBanner } from "./helpers";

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

      await page.getByLabel(/email/i).fill("invalid@example.com");
      await page.getByLabel(/^password$/i).fill("wrongpassword");
      await page.getByRole("button", { name: /log\s*in/i }).click();

      await expect(page.getByText(/invalid email or password|failed|error/i)).toBeVisible({
        timeout: 15000,
      });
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
    test("should land on chat or dashboard @needs-backend", async ({ page }) => {
      await page.goto("/");
      await dismissCookieBanner(page);

      // 非管理员进 /chat，管理员进 /dashboard（use-auth.ts:129）
      await expect(page).toHaveURL(/chat|dashboard/);
    });

    test("should show account menu @needs-backend", async ({ page }) => {
      await page.goto("/dashboard");
      await dismissCookieBanner(page);

      // header 的头像按钮原本没有可访问名，屏幕阅读器读不出来；
      // 已补 aria-label="Account menu"，这里按可访问名断言。
      await expect(page.getByRole("button", { name: /account menu/i })).toBeVisible();
    });
  });
});
