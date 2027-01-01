import { test as setup } from "@playwright/test";
import path from "path";

import { setCookieConsent } from "./helpers";

const authFile = path.join(__dirname, "../.playwright/.auth/user.json");

/**
 * 登录一次，把会话存给其余用例复用。
 *
 * 走前端自己的 /api/auth/login，而不是去点登录按钮：生产构建首次打开时表单还没
 * hydrate，点击会触发浏览器原生表单提交（`<form onSubmit>` 没有 action，默认 GET），
 * 整页刷回 /login、字段被清空，既没有 XHR 响应也没有错误文案——这条路径上等多久
 * 都等不到「登录成功」。用接口登录拿 Set-Cookie 后落盘，快且不依赖时序；
 * 表单本身能不能登录由 auth.spec.ts 的「should log in through the form」单独验证。
 *
 * 默认账号与 README 六、快速开始里 `make seed` 建出来的一致（admin@example.com / admin123）。
 */
setup("authenticate", async ({ page }) => {
  const testEmail = process.env.TEST_USER_EMAIL || "admin@example.com";
  const testPassword = process.env.TEST_USER_PASSWORD || "admin123";

  const resp = await page.request.post("/api/auth/login", {
    data: { email: testEmail, password: testPassword },
  });

  if (!resp.ok()) {
    const body = await resp.text().catch(() => "");
    throw new Error(
      "API 登录失败：POST /api/auth/login 返回 " +
        resp.status() +
        "，账号 " +
        testEmail +
        "。响应：" +
        body.slice(0, 160) +
        "。先确认后端在跑、账号存在（make seed，或用 TEST_USER_EMAIL / TEST_USER_PASSWORD 指定）。",
    );
  }

  // 访问一次同源页面，把"cookie 已同意"写进 localStorage，
  // 这样 storageState 里就带上它，后续用例不会一进页面就被弹窗盖住底部按钮。
  await page.goto("/login");
  await setCookieConsent(page);

  await page.context().storageState({ path: authFile });
});
