import { test as setup, expect } from "@playwright/test";
import path from "path";

import { dismissCookieBanner } from "./helpers";

const authFile = path.join(__dirname, "../.playwright/.auth/user.json");

/**
 * 登录一次，把会话存给其余用例复用。
 *
 * 默认账号与 README 六、快速开始里 `make seed` 建出来的一致（admin@example.com / admin123）。
 * 此前默认是 test@example.com / TestPassword123!，种子里没有这个人——
 * 不设环境变量时这个 setup 必然失败，而它一失败，所有依赖它的用例一条都不会跑。
 */
setup("authenticate", async ({ page }) => {
  const testEmail = process.env.TEST_USER_EMAIL || "admin@example.com";
  const testPassword = process.env.TEST_USER_PASSWORD || "admin123";

  await page.goto("/login");
  await dismissCookieBanner(page);

  await page.getByLabel(/email/i).fill(testEmail);
  await page.getByLabel(/^password$/i).fill(testPassword);
  await page.getByRole("button", { name: /log\s*in/i }).click();

  // 登录成功即离开 /login：非管理员去 /chat，管理员去 /dashboard
  await expect(page).not.toHaveURL(/\/login/, { timeout: 15000 });

  await page.context().storageState({ path: authFile });
});
