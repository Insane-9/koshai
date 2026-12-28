/**
 * Mira does the work, and forms fill from one sentence: node e2e/tools.mjs [--shots <dir>]. Spends nothing.
 * The list of abilities, a list as plain rows, an invoice made by talking, and the "Say it" bar on a form.
 */
import { chromium } from "playwright-core";
import { fakeVoice } from "./fake-voice.mjs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
await fakeVoice(context, BASE).then((v) => { context.voice = v; });
const page = await context.newPage();
const { hear, listening } = context.voice.on(page);
page.setDefaultTimeout(15000);
const shot = async (name) => { if (at > 0) await page.screenshot({ path: `${process.argv[at + 1]}/tools-${name}.png` }); console.log(`  ✓ ${name}`); };
const bubbles = page.locator("[role=log] li:has(> div)");
const last = (pattern) => bubbles.last().getByText(pattern).first().waitFor();
const tell = async (text) => { await page.getByLabel("Message Mira").fill(text); await page.locator("button[aria-label=Send]:enabled").waitFor(); /* she is still answering until then */ await page.getByLabel("Message Mira").press("Enter"); await bubbles.filter({ hasText: text }).last().waitFor(); };
let failed = "";
try {
  await signUp(page, BASE, "tools");
  await page.goto(`${BASE}/copilot`);
  await page.getByRole("button", { name: "See everything I can do" }).click();
  await page.waitForFunction(() => document.querySelectorAll("[role=log] section li, main section li").length > 40);
  await shot("everything-she-can-do");

  await tell("add a customer called Globex Retail in Karnataka");
  for (let i = 0; i < 4 && !(await page.getByRole("button", { name: /^Yes/ }).count()); i += 1) await page.waitForTimeout(500);
  await tell("yes");
  await last(/Globex/);
  await tell("invoice Globex 50,000 for robot servicing plus 18% GST");
  await last(/50,000/);
  await tell("yes");
  await last(/invoice|draft/i);
  await tell("show my customers");
  await last(/Globex Retail/);
  if (/[{}"]\s*:/.test(await bubbles.last().innerText())) throw new Error("raw data is showing in a reply");
  await shot("asked-and-done");

  await page.goto(`${BASE}/receivables`);
  await page.getByRole("button", { name: "New invoice" }).click();
  const form = page.getByRole("dialog").last();
  await form.getByRole("button", { name: "Speak to fill this form" }).click();
  await listening();
  await hear("Globex, robot arm calibration, 2,50,000, 18% GST");
  await form.getByText(/Filled Customer/).waitFor();
  const got = [await form.getByLabel("Line 1 description").inputValue(), await form.getByLabel("Line 1 rate").inputValue(), await form.getByLabel("Line 1 GST rate").inputValue()];
  if (!/robot arm calibration/i.test(got[0]) || !/2,?50,?000/.test(got[1]) || got[2] !== "1800") throw new Error(`the form got ${JSON.stringify(got)}`);
  await shot("form-filled-by-voice");
} catch (err) { failed = err.message; if (at > 0) await page.screenshot({ path: `${process.argv[at + 1]}/tools-failure.png` }); }
await browser.close();
console.log(failed ? `FAILED ${failed}` : "tools e2e passed");
process.exit(failed ? 1 : 0);
