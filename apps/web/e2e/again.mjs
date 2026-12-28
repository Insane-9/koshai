/** Every way to end a conversation with Mira, and after each she answers to her name again: node e2e/again.mjs. Spends nothing. */
import { chromium } from "playwright-core";
import { fakeVoice } from "./fake-voice.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const problems = [];
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: "en-IN" });
await context.addInitScript(() => window.localStorage.setItem("koshai.welcome-hidden", "1"));
const voice = await fakeVoice(context, BASE, { wake: true });
const page = await context.newPage();
page.setDefaultTimeout(9000);
page.on("pageerror", (e) => problems.push(e.message));
const { hear } = voice.on(page);
const one = () => page.waitForFunction(() => document.querySelectorAll("[data-mood]").length === 1); // the window has finished closing
const mood = async (is) => { await one(); await page.locator(`[data-mood="${is}"]`).waitFor({ timeout: 7000 }); };
const orb = async () => { await one(); await page.locator("[data-mood]").click(); };
const press = (name) => page.getByRole("button", { name, exact: true }).click();
const hide = async () => { await page.keyboard.press("Escape"); await page.waitForTimeout(400); };
const WAYS = {
  "End conversation, in the diamond's panel": async () => { await orb(); await press("End conversation"); },
  "End conversation, while she is thinking": async () => { await hear("what is my cash balance"); await page.waitForTimeout(950); await orb(); await press("End conversation"); },
  "End, in the strip above the message box": async () => { await page.getByRole("button", { name: /^End/ }).first().click(); },
  "the cross of the window": async () => { await press("Close"); },
  "saying I'm done": async () => { await hear("I'm done"); await page.getByLabel("Message Mira").waitFor({ state: "detached" }); },
  "the switch off, and on again": async () => { await hide(); await orb(); const s = page.getByRole("switch", { name: "Listen for Hey Mira" }); await s.click(); await mood("still"); await s.click(); await hide(); },
  "the switch off, then Talk now, then ended": async () => { await hide(); await orb(); await page.getByRole("switch", { name: "Listen for Hey Mira" }).click(); await mood("still"); await page.getByText("Off, so she cannot hear her name").waitFor(); await press("Talk now"); await mood("listening"); await hide(); await mood("still"); await orb(); await page.getByRole("switch", { name: "Listen for Hey Mira" }).click(); await hide(); },
};
try {
  await page.goto(`${BASE}/try`);
  await page.getByRole("button", { name: "Continue without an account" }).click();
  await page.waitForURL("**/home");
  for (const [how, end] of Object.entries(WAYS)) {
    try {
      if (!(await page.locator('[data-mood="listening"]').isVisible())) { await mood("waiting"); await page.waitForTimeout(700); await hear("hey mira"); await mood("listening"); }
      await page.waitForTimeout(500);
      await end();
      await mood("waiting");
      await page.waitForTimeout(700);
      await hear("hey mira");
      await mood("listening");
      console.log(`  ✓ ${how}`);
    } catch (e) {
      problems.push(`deaf after: ${how} (${await page.locator("[data-mood]").getAttribute("data-mood").catch(() => "?")}) ${e.message.split("\n")[0]}`);
      await page.goto(`${BASE}/home`); await page.evaluate(() => window.localStorage.setItem("koshai.kosh.wake", "1")); await page.reload();
    }
  }
} catch (e) { problems.push(e.message); }
await browser.close();
console.log(problems.length ? `FAILED\n${problems.map((p) => `  ✗ problem ${p}`).join("\n")}` : "again passed");
process.exit(problems.length ? 1 : 0);
