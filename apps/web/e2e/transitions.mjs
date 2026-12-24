/**
 * Every click has a transition: node e2e/transitions.mjs
 *
 * On every page: each visible clickable eases its colour and press, each page and tab panel animates in.
 * Then the overlays (menu, popover, palette, dialog, Mira, phone drawer) must animate both open and closed.
 * With reduced motion, nothing may take noticeable time.
 */
import { chromium } from "playwright-core";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const ROUTES = ["/home", "/capture", "/approvals", "/ledger", "/ledger/accounts", "/reports", "/ledger/close", "/payables", "/receivables", "/cards", "/payroll",
  "/people", "/contracts", "/copilot", "/compliance", "/org", "/audit", "/trust", "/integrations", "/workflows", "/settings"];
const problems = [];
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
// Record every animation as it starts, by name, with the state of its element.
await context.addInitScript(() => {
  window.__played = [];
  document.addEventListener("animationstart", (e) => window.__played.push(`${e.animationName}:${e.target.dataset?.state ?? ""}`), true);
  const animate = Element.prototype.animate;
  Element.prototype.animate = function (...args) { window.__played.push(`js:${this.id || this.dataset?.widget || this.tagName}`); return animate.apply(this, args); };
});
const page = await context.newPage();
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
const reset = (on = page) => on.evaluate(() => { window.__played.length = 0; });
const played = () => page.evaluate(() => [...window.__played]);
const audit = (on = page) => on.evaluate(() => {
  const bad = [];
  let count = 0;
  for (const el of document.querySelectorAll("a, button, summary, select, tr[tabindex], [role=button], [role=menuitem], [role=tab], [role=radio], [role=switch]")) {
    if (!el.checkVisibility()) continue;
    count += 1;
    const s = getComputedStyle(el);
    const slow = s.transitionDuration.split(",").some((d) => parseFloat(d) >= 0.1);
    if (!slow || !/background-color/.test(s.transitionProperty) || !/scale/.test(s.transitionProperty)) bad.push(`${el.tagName} "${(el.textContent || el.ariaLabel || "").trim().slice(0, 30)}" (${s.transitionProperty.slice(0, 40)}, ${s.transitionDuration})`);
  }
  return { count, bad: bad.slice(0, 3), total: bad.length };
});
async function overlay(name, open, close, opened, closed) {
  try {
    await reset(); await open(); await page.waitForTimeout(450);
    if (!(await played()).some((p) => opened.test(p))) problems.push(`${name}: no opening animation (${await played()})`);
    await reset(); await close(); await page.waitForTimeout(450);
    if (!(await played()).some((p) => closed.test(p))) problems.push(`${name}: no closing animation (${await played()})`);
    if (await page.locator("[data-leaving]").count()) problems.push(`${name}: a leaving copy stayed on the page`);
    console.log(`  ✓ ${name}`);
  } catch (err) { problems.push(`${name}: ${err.message.split("\n")[0]}`); }
}
const escape = () => page.keyboard.press("Escape");

try {
  await signUp(page, BASE, "motion");
  let total = 0;
  const walk = async (tab_, routes) => {
    for (const route of routes) {
      await tab_.goto(BASE + route);
      await tab_.locator("main button, main a").first().waitFor({ timeout: 20000 });
      await tab_.waitForLoadState("networkidle");
      const seen = await audit(tab_);
      total += seen.count;
      if (seen.total) problems.push(`${route}: ${seen.total} without a transition, e.g. ${seen.bad.join("; ")}`);
      for (const tab of await tab_.locator("main [role=tab]").all()) {
        if (await tab.getAttribute("data-state") === "active") continue;
        await reset(tab_); await tab.click();
        const rose = await tab_.waitForFunction(() => window.__played.some((p) => p.startsWith("rise")), null, { timeout: 3000 }).catch(() => null);
        if (!rose) problems.push(`${route}: tab "${(await tab.innerText()).trim()}" does not animate`);
        const after = await audit(tab_);
        if (after.total) problems.push(`${route} after tab: ${after.bad.join("; ")}`);
      }
    }
  };
  const pages = [page, await context.newPage(), await context.newPage()];
  await Promise.all(pages.map((p, n) => walk(p, ROUTES.filter((_, k) => k % 3 === n))));
  await Promise.all(pages.slice(1).map((p) => p.close()));
  console.log(`  ✓ ${total} clickables on ${ROUTES.length} pages`);

  await page.goto(`${BASE}/home`);
  await page.waitForLoadState("networkidle");
  await reset();
  await page.getByRole("link", { name: "Approvals" }).first().click();
  await page.waitForURL("**/approvals**");
  await page.waitForTimeout(400);
  if (!(await played()).includes("js:main")) problems.push("changing page does not animate");
  console.log("  ✓ page change");

  await overlay("user menu", () => page.locator("header [aria-haspopup=menu]").last().click(), escape, /^pop:open/, /^pop-out:closed/);
  await overlay("notifications", () => page.getByRole("button", { name: /notification/i }).first().click(), escape, /^pop:open/, /^pop-out:closed/);
  await overlay("command palette", () => page.keyboard.press("Control+k"), escape, /^pop:open/, /^pop-out:closed/);
  await overlay("shortcuts dialog", () => page.getByRole("button", { name: "Keyboard shortcuts" }).click(), escape, /^pop:open/, /^pop-out:closed/);
  await overlay("Mira", () => page.getByRole("button", { name: "Ask Mira" }).click(), escape, /^dock-in:open/, /^dock-out:closed/);
  await page.goto(`${BASE}/home`);
  await page.waitForLoadState("networkidle");
  await overlay("dashboard studio (removed at once)", () => page.getByRole("button", { name: /^Customise/ }).click(), escape, /^dock-in:open/, /^dock-out:closed/);
  await page.setViewportSize({ width: 375, height: 812 });
  await overlay("phone navigation (removed at once)", () => page.getByRole("button", { name: "Open navigation" }).click(), () => page.getByRole("button", { name: "Close navigation" }).click(), /^drawer-in/, /^drawer-out/);

  await page.emulateMedia({ reducedMotion: "reduce" });
  const slow = await page.evaluate(() => [...document.querySelectorAll("a, button")].filter((el) => getComputedStyle(el).transitionDuration.split(",").some((d) => parseFloat(d) > 0.01)).length);
  if (slow) problems.push(`${slow} controls still move with reduced motion`);
  console.log("  ✓ reduced motion");
} catch (err) { problems.push(err.message); }
await browser.close();
console.log(problems.length ? `\nFAILED\n${problems.join("\n")}` : "\nTransitions: all checks passed");
process.exit(problems.length ? 1 : 0);
