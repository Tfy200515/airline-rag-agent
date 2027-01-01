import type { Page } from "@playwright/test";

/**
 * 关掉 cookie 同意弹窗。
 *
 * 弹窗首次访问时覆盖在视口底部，任何 `click()` 都会被它拦掉——此前几条用例报的
 * `click: Test timeout of 30000ms exceeded` 就是这个原因，不是元素不存在。
 * 已同意过（setup 已处理）时这里是一个空操作。
 */
export async function dismissCookieBanner(page: Page): Promise<void> {
  const accept = page.getByRole("button", { name: /accept all/i });
  // 弹窗是 client 组件，导航刚完成时可能还没挂出来，先给它几秒
  const appeared = await accept
    .waitFor({ state: "visible", timeout: 5000 })
    .then(() => true)
    .catch(() => false);
  if (!appeared) return;

  await accept.click({ timeout: 5000 }).catch(async () => {
    // 点不到（被别的浮层挡住，或还没 hydrate）就直接写同意记录，
    // 弹窗靠 localStorage 里的 cookie.consent 决定显示与否。
    await setCookieConsent(page);
  });
  await accept.waitFor({ state: "hidden", timeout: 5000 }).catch(() => {});
}

/**
 * 直接写入"已同意"记录，避免弹窗盖住底部按钮。
 *
 * 结构取自 src/components/marketing/cookie-banner.tsx：`cookie.consent` 里
 * `decided_at` 必须是字符串，否则被判为未决定、弹窗照旧显示。
 */
export async function setCookieConsent(page: Page): Promise<void> {
  await page.evaluate(() => {
    window.localStorage.setItem(
      "cookie.consent",
      JSON.stringify({
        essential: true,
        analytics: true,
        functional: true,
        decided_at: new Date().toISOString(),
      }),
    );
  });
}

/**
 * 等 React 接管页面（hydration 完成）再交互。
 *
 * 生产构建首次打开时，SSR 已经把表单画出来了，`toBeVisible()` 立刻为真，
 * 但按钮上还没有 onClick——此时点提交会走浏览器原生表单提交
 * （`<form onSubmit>` 没有 action，默认 GET），整页刷回当前 URL、字段被清空。
 * React 在 hydrate 时会给 DOM 节点挂 `__reactFiber$` / `__reactProps$` 属性，
 * 以此作为"事件处理器已就位"的判据。
 */
export async function waitForHydration(page: Page): Promise<void> {
  await page.waitForFunction(
    () => {
      const node = document.querySelector("form, main button, main a, main");
      if (!node) return false;
      return Object.keys(node).some(
        (key) => key.startsWith("__reactFiber$") || key.startsWith("__reactProps$"),
      );
    },
    undefined,
    { timeout: 20000 },
  );
}
