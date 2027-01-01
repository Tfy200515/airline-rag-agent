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
  if (await accept.isVisible().catch(() => false)) {
    await accept.click();
    await accept.waitFor({ state: "hidden" }).catch(() => {});
  }
}
