/** Try it without an account, run out of credits, ask, and get more: node e2e/demo.mjs [--shots <dir>]. Spends nothing. */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { openMira } from "./open-mira.mjs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const check = (ok, why) => { if (!ok) problems.push(why); else console.log(`  ✓ ${why}`); };
const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: join(SHOTS, `demo-${name}.png`) }); };
const browser = await chromium.launch({ channel: "chrome", headless: true });

async function person(width, height) {
  const ctx = await browser.newContext({ viewport: { width, height }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) problems.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  page.on("response", (r) => { if (r.status() >= 500) problems.push(`${r.status()} ${r.url()}`); });
  return page;
}
const withSarvam = (page) => page.context().route("**/api/**/auth/session", async (route) => { // the credits only show where there is a key
  const r = await route.fetch();
  const body = await r.json().catch(() => null);
  await route.fulfill(body?.ai_provider ? { response: r, json: { ...body, ai_provider: "sarvam" } } : { response: r });
});
const fits = (page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

try {
  console.log("a visitor opens the demo");
  const guest = await person(1280, 860);
  await guest.goto(BASE);
  await guest.getByRole("link", { name: "Try it now" }).first().click();
  await guest.waitForURL("**/try");
  check(await guest.getByRole("link", { name: "Create an account" }).isVisible() && await guest.getByRole("link", { name: "Sign in", exact: true }).isVisible(), "the next page also offers an account and sign-in");
  await guest.waitForTimeout(600);
  await shot(guest, "try");
  await guest.getByRole("button", { name: "Continue without an account" }).click();
  await guest.waitForURL("**/home");
  await guest.getByText("Sample business.").waitFor();
  await guest.getByText("₹5,38,400").first().waitFor();
  check(true, "a business with money in it opens, no sign-in");
  await shot(guest, "home");

  console.log("an expense becomes an entry");
  check(await guest.getByRole("button", { name: "Ask Mira" }).count() === 0 && await guest.getByText("Say what happened").count() === 0, "one button for Mira");
  await openMira(guest);
  const box = guest.getByLabel("Message Mira");
  await box.fill("Paid 2,500 to Ramesh for petrol, cash");
  await box.press("Enter");
  await guest.getByRole("button", { name: /^(Yes|Post|Log|Confirm|Save)/ }).first().waitFor();
  await shot(guest, "draft");
  await guest.waitForFunction(() => !document.querySelector("[aria-label='Message Mira']")?.disabled);
  await box.fill("yes");
  await box.press("Enter");
  await guest.waitForResponse((r) => r.url().includes("/assistant/turn") && r.ok());
  await guest.waitForTimeout(800);
  await shot(guest, "posted");
  await guest.goto(`${BASE}/ledger`);
  await guest.getByText(/Paid Ramesh/).first().waitFor();
  check(true, "after a yes it is in the ledger");
  await shot(guest, "ledger");

  console.log("staying inside, and coming back");
  await guest.goto(BASE);
  await guest.getByRole("link", { name: "Try it now" }).first().click();
  await guest.getByRole("button", { name: "Go back to the demo" }).click();
  await guest.waitForURL("**/home");
  check(true, "the front page stays open to a visitor, and the demo is still there");

  console.log("out of credits");
  await withSarvam(guest);
  await guest.reload();
  await guest.getByRole("button", { name: "AI credits: 5 left" }).waitFor();
  const owner = await person(1280, 860);
  await signUp(owner, BASE, "owner");
  await owner.goto(`${BASE}/settings?tab=admin`);
  await owner.getByText("People and their AI credits").waitFor();
  await owner.locator("li", { hasText: "owner-" }).first().waitFor();
  check(true, "the admin page lists the accounts");
  await shot(owner, "accounts");
  await owner.getByRole("radio", { name: "Demo visitors" }).or(owner.getByRole("button", { name: "Demo visitors" })).first().click();
  await owner.getByRole("button", { name: "Set amount" }).first().click();
  await owner.getByLabel("Credits left for Demo visitor").fill("0");
  await owner.getByRole("button", { name: "Save", exact: true }).first().click();
  await owner.getByText("Demo visitor now has 0 credits").waitFor();
  await shot(owner, "admin");
  await guest.reload();
  const chip = guest.getByRole("button", { name: "No AI credits left" });
  await chip.click();
  await guest.getByText(/You have no AI credits left/).first().waitFor();
  await shot(guest, "none");
  await guest.getByRole("button", { name: "Ask for more credits" }).first().click();
  await guest.getByText("The admin has your request.", { exact: false }).first().waitFor();
  check(true, "with nothing left the visitor is told, and can ask");

  console.log("the owner opens the app");
  await owner.goto(`${BASE}/home`);
  const ask = owner.getByRole("dialog", { name: "More AI credits asked for" });
  await ask.waitFor();
  await owner.waitForTimeout(400);
  await shot(owner, "popup");
  await ask.getByRole("button", { name: "Give 50" }).click();
  await ask.waitFor({ state: "detached" });
  check(true, "the request pops up, and one press answers it");
  await guest.reload();
  await guest.getByRole("button", { name: "AI credits: 50 left" }).waitFor();
  check(true, "the visitor has credits again");

  console.log("leaving, and small screens");
  // The browser is slow to finish signing out, and "Hey Mira" or a page still loading asks for something meanwhile.
  await guest.context().route("**/auth/logout", async (route) => { const r = await route.fetch(); await guest.waitForTimeout(5000); await route.fulfill({ response: r }); });
  const visited = [];
  guest.on("framenavigated", (f) => { if (f === guest.mainFrame()) visited.push(new URL(f.url()).pathname); });
  await guest.getByRole("button", { name: "Leave", exact: true }).click();
  await guest.getByRole("button", { name: "Leaving…" }).waitFor({ timeout: 800 }).catch(() => problems.push("pressing Leave shows nothing"));
  await guest.waitForTimeout(600);
  await guest.getByRole("link", { name: "Bills to pay" }).first().evaluate((a) => a.click());
  await guest.waitForURL(`${BASE}/`).catch(() => undefined);
  await guest.waitForTimeout(800);
  check(visited.length > 0 && visited.at(-1) === "/" && !visited.includes("/try"), `leaving goes to the front page and nowhere else (${visited.join(", ") || "nowhere"})`);
  for (const [width, height] of [[320, 640], [390, 844], [820, 1100]]) {
    const phone = await person(width, height);
    await withSarvam(phone);
    await phone.goto(`${BASE}/try`);
    await phone.getByRole("button", { name: "Continue without an account" }).waitFor();
    check(await fits(phone), `/try at ${width}: nothing sticks out sideways`);
    await phone.getByRole("button", { name: "Continue without an account" }).click();
    await phone.getByRole("button", { name: "Talk to Mira" }).waitFor();
    await phone.waitForTimeout(700);
    check(await fits(phone), `the demo at ${width}: nothing sticks out sideways`);
    const menu = await phone.getByRole("button", { name: "Account menu" }).boundingBox();
    check(await phone.getByRole("button", { name: /^AI credits/ }).isVisible() && menu.x + menu.width <= width, `the top bar at ${width}: credits and account menu are on screen`);
    await shot(phone, `home-${width}`);
    await phone.context().close();
  }
} catch (error) {
  problems.push(`flow: ${error.message.split("\n").slice(0, 3).join(" ")}`);
  for (const c of browser.contexts()) for (const [i, p] of c.pages().entries()) await shot(p, `failed-${browser.contexts().indexOf(c)}-${i}`);
} finally {
  await browser.close();
}
if (problems.length) { console.log(`\n${problems.length} problem(s):`); for (const p of problems) console.log(`  ✗ ${p}`); process.exit(1); }
console.log("\nAll good.");
