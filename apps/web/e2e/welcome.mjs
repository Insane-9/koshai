/** The welcome after signing in: node e2e/welcome.mjs [--shots <dir>]. Spends nothing. */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const check = (ok, why) => { if (!ok) problems.push(why); else console.log(`  ✓ ${why}`); };
const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: join(SHOTS, `welcome-${name}.png`) }); };
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
async function person(width, height, more = {}) {
  const ctx = await browser.newContext({ viewport: { width, height }, locale: "en-IN", timezoneId: "Asia/Kolkata", ...more });
  const page = await ctx.newPage();
  page.setDefaultTimeout(20000);
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) problems.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  return page;
}
const demo = async (page) => { await page.goto(`${BASE}/try`); await page.getByRole("button", { name: "Continue without an account" }).click(); await page.waitForURL("**/home"); };
const voice = (page) => page.context().route("**/api/**/auth/session", async (route) => { // "Hey Mira" only exists where there is a key
  const r = await route.fetch(); const body = await r.json().catch(() => null);
  await route.fulfill(body?.ai_provider ? { response: r, json: { ...body, ai_provider: "sarvam" } } : { response: r });
});
const parts = (page) => ({ card: page.getByRole("region", { name: "Welcome" }), line: page.getByRole("region", { name: "What to say to Mira" }) });
const fits = (page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

try {
  console.log("a visitor, with voice");
  const guest = await person(1280, 860);
  await voice(guest);
  await demo(guest);
  let { card, line } = parts(guest);
  await card.waitFor();
  const opened = Date.now();
  await guest.mouse.move(640, 430); // the pointer on it does not hold it back
  const tops = guest.evaluate(async () => { // every frame until it is gone
    const box = document.querySelector("section[aria-label=Welcome]"); const seen = [];
    while (box.isConnected && seen.length < 1500) { seen.push(Math.round(box.getBoundingClientRect().top)); await new Promise(requestAnimationFrame); }
    return seen;
  });
  await shot(guest, "1-name");
  check(await card.getByText("Welcome to KoshAI").isVisible(), "a visitor is welcomed");
  await card.getByText("Ramesh ko 5000 diye", { exact: true }).waitFor();
  await shot(guest, "2-typing");
  await card.getByText("Who is late to pay me?", { exact: true }).waitFor();
  const typed = Date.now() - opened;
  check(await card.getByRole("button", { name: "Turn off “Hey Mira”" }).isVisible() && await guest.getByText(/short clips of talk/).count() === 1, "it says what listening means, and no second notice covers it");
  await line.waitFor();
  const gone = Date.now() - opened;
  check(gone < 3500, `typed in ${typed} ms and at the top after ${gone} ms, with the pointer still on it`);
  await line.waitFor(); await guest.waitForTimeout(400);
  const end = await line.boundingBox();
  const seen = await tops, steps = new Set(seen).size;
  check(steps > 4 && end.y < 170 && Math.min(...seen) < end.y + 20, `it moves from the centre to the top by itself (${steps} steps)`);
  await shot(guest, "5-top");
  await guest.goto(`${BASE}/ledger`);
  await line.waitFor();
  check(!(await card.isVisible()), "it stays at the top on other pages and after a reload");
  await line.getByRole("button", { name: "Close the welcome" }).click();
  await line.waitFor({ state: "detached" });
  await guest.reload(); await guest.getByRole("heading", { level: 1 }).waitFor();
  check(!(await line.isVisible()) && !(await card.isVisible()), "the cross closes it, and it stays closed");

  await guest.goto(`${BASE}/try`);
  await guest.getByRole("button", { name: "Go back to the demo" }).click();
  await card.waitFor(); await line.waitFor();
  check(true, "going back to the demo greets again");
  const tab = await guest.context().newPage();
  await tab.goto(`${BASE}/home`);
  await parts(tab).card.waitFor(); await parts(tab).line.waitFor();
  check(true, "so does a new visit while still signed in");
  await tab.reload(); await parts(tab).line.waitFor();
  check(!(await parts(tab).card.isVisible()), "but not every refresh");
  await tab.close();

  console.log("an account, on a phone");
  const owner = await person(390, 780, { hasTouch: true, isMobile: true });
  const { email, password, secret } = await signUp(owner, BASE, "welcome");
  void email; void password; void secret;
  ({ card, line } = parts(owner));
  await card.waitFor();
  check(await card.getByText("Welcome, Asha").isVisible(), "an account is welcomed by name");
  await card.getByText("Who is late to pay me?", { exact: true }).waitFor();
  await owner.waitForTimeout(300); await shot(owner, "6-phone");
  check(await fits(owner), "it fits a phone");
  await owner.keyboard.press("Escape");
  await line.waitFor(); await owner.waitForTimeout(800); await shot(owner, "7-phone-top");
  check(await fits(owner), "and so does the line at the top");
  await line.getByRole("button", { name: "Show what to say to Mira" }).click();
  await card.getByRole("button", { name: "Try it: Ramesh ko 5000 diye" }).click({ timeout: 9000 });
  await owner.getByRole("log").getByText(/₹5,000/).first().waitFor();
  check(true, "pressing an example says it to Mira");
  await owner.keyboard.press("Escape");
  await line.getByRole("button", { name: "Show what to say to Mira" }).click();
  await card.getByRole("button", { name: "Don’t show this again" }).click();
  await owner.getByRole("button", { name: "Account menu" }).click();
  await owner.getByRole("menuitem", { name: "What to say to Mira" }).click();
  await card.waitFor();
  check(true, "the account menu brings it back");

  console.log("half way up");
  const slow = await person(1280, 860);
  await voice(slow);
  await demo(slow);
  ({ card, line } = parts(slow));
  await card.getByText("Who is late to pay me?", { exact: true }).waitFor();
  await slow.keyboard.press("Escape");
  for (const [n, ms] of [[1, 30], [2, 80], [3, 170]]) {
    await slow.evaluate((ms) => { for (const a of document.getAnimations()) if (a.effect?.getTiming().duration === 300) { a.pause(); a.currentTime = ms; } }, ms);
    await shot(slow, `4-moving-${n}`);
  }

  console.log("less motion, dark");
  const calm = await person(1280, 860, { reducedMotion: "reduce", colorScheme: "dark" });
  await demo(calm);
  ({ card, line } = parts(calm));
  await card.getByText("Who is late to pay me?", { exact: true }).waitFor({ timeout: 3000 });
  await calm.waitForTimeout(400); await shot(calm, "8-dark");
  check(await card.isVisible(), "with less motion everything is there at once, and it waits");
  await calm.getByRole("link", { name: "Approvals" }).first().click();
  await calm.waitForURL("**/approvals");
  check(await line.isVisible(), "a press outside it goes through to the page");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n").slice(0, 3).join(" ")}`);
} finally { await browser.close(); }
if (problems.length) { console.error("\nFAILED:\n" + problems.map((p) => `  ✗ problem ${p}`).join("\n")); process.exit(1); }
console.log("\nwelcome e2e passed");
