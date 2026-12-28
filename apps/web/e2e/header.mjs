/** The bar at the top of the app on phones: every button on screen, uncovered, and still there after scrolling and typing.
 *  node e2e/header.mjs [--shots <dir>]. No Sarvam key or credits needed. */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const ROUTES = ["/home", "/cash-plan", "/capture", "/approvals", "/reminders", "/ledger", "/ledger/accounts", "/reports", "/ledger/close", "/payables", "/receivables", "/cards", "/payroll", "/people", "/contracts", "/copilot", "/compliance", "/org", "/audit", "/trust", "/integrations", "/workflows", "/settings"];
const [part, parts] = (process.env.PART ?? "1/1").split("/").map(Number); // PART=1/2 and PART=2/2 can run side by side
const NEEDED = ["Open navigation", "Sarvam credits", "Search", "Notifications", "Account menu"];
const problems = [];

const browser = await chromium.launch({ channel: "chrome", headless: true });
const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, serviceWorkers: "block", locale: "en-IN", timezoneId: "Asia/Kolkata" });
await ctx.addInitScript(() => window.localStorage.setItem("koshai.welcome-hidden", "1")); // it has its own suite
const page = await ctx.newPage();
page.setDefaultTimeout(15000);
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
// The credits chip shows only with a Sarvam key, so the test answers for the server and spends nothing.
await page.route("**/auth/session", async (route) => {
  const res = await route.fetch();
  const body = await res.json().catch(() => null);
  if (!body) return route.fulfill({ response: res });
  return route.fulfill({ response: res, json: { ...body, ai_provider: "sarvam" } });
});
await page.route("**/assistant/credits", (route) => route.fulfill({ json: { credit_micro: 1_089_790_000, spent_micro: 12_000_000, stop_at_micro: 871_830_000, stop_percent: 80, spent_before_micro: 0, paused: false, editable: true, balance_set_at: null, model: "m", models: [{ id: "m", name: "Sarvam 105B", note: "", input_inr: "4", output_inr: "16" }], items: [] } }));

/** What is wrong with the bar right now: buttons missing, off screen, squashed or under something else. */
const look = () => page.evaluate((needed) => {
  const bad = [], bar = document.querySelector("header"), box = bar.getBoundingClientRect(), vw = document.documentElement.clientWidth;
  if (Math.abs(box.top) > 1) bad.push(`the bar moved to ${Math.round(box.top)}`);
  const root = bar.parentElement.parentElement;
  if (document.documentElement.scrollHeight > window.innerHeight + 1) bad.push(`the whole page scrolls (${document.documentElement.scrollHeight})`);
  if (root.scrollHeight > root.clientHeight + 1) bad.push(`the frame can be pushed (${root.scrollHeight})`);
  if (document.documentElement.scrollWidth > window.innerWidth + 1) bad.push("sideways scroll");
  for (const name of needed) {
    const el = [...bar.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? "").startsWith(name));
    const r = el?.getBoundingClientRect();
    if (!r?.width) { bad.push(`${name} is missing`); continue; }
    if (r.left < 0 || r.right > vw) bad.push(`${name} is off screen (${Math.round(r.right)} of ${vw})`);
    if (r.width < 28) bad.push(`${name} is squashed to ${Math.round(r.width)}`);
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (!el.contains(top)) bad.push(`${name} is covered by ${top?.closest("[data-sonner-toast]") ? "a message" : top?.tagName}`);
  }
  return bad;
}, NEEDED);
const check = async (where) => { for (const b of await look()) problems.push(`${where}: ${b}`); };

try {
  await signUp(page, BASE, "header");
  await page.evaluate(() => window.localStorage.removeItem("koshai.kosh.wake-told"));
  await page.goto(`${BASE}/home`);
  await page.locator("button[aria-label^=\"Sarvam credits\"]").waitFor({ state: "attached" });
  for (const wait of [300, 1500, 3000]) { await page.waitForTimeout(wait); await check(`just opened +${wait}`); }
  if (SHOTS) await page.screenshot({ path: join(SHOTS, "header-open.png") });
  for (const route of ROUTES.filter((_, i) => i % parts === part - 1)) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${BASE}${route}`);
    await page.waitForLoadState("networkidle");
    await page.locator("header").first().waitFor();
    for (const width of [320, 360, 390, 430]) {
      await page.setViewportSize({ width, height: 740 });
      await page.waitForTimeout(120);
      await check(`${route} at ${width}`);
      if (SHOTS && route === "/home") await page.screenshot({ path: join(SHOTS, `header-${width}.png`), clip: { x: 0, y: 0, width, height: 140 } });
    }
    await page.mouse.move(190, 400);
    await page.mouse.wheel(0, 20000);
    await page.waitForTimeout(150);
    await page.locator("#main input:visible, #main textarea:visible").last().focus({ timeout: 500 }).catch(() => undefined);
    await page.setViewportSize({ width: 390, height: 420 }); // the keyboard opens
    await page.waitForTimeout(150);
    await check(`${route} after scrolling, keyboard open`);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(100);
    await check(`${route} after the keyboard closes`);
  }
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitemradio", { name: "Dark" }).click();
  if (!(await page.evaluate(() => document.documentElement.classList.contains("dark") || document.documentElement.dataset.theme === "dark"))) problems.push("the theme button did not turn dark mode on");
} catch (err) { problems.push(err.message); }
await browser.close();
const unique = [...new Set(problems)];
console.log(unique.length ? `${unique.length} problem(s)\n${unique.map((p) => `✗ ${p}`).join("\n")}` : "header passed: every button stays on screen on phones");
process.exit(unique.length ? 1 : 0);
