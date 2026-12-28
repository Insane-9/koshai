/**
 * Reminders and speak-to-type, in a real browser, against a running stack (no Sarvam key needed):
 *
 *   node e2e/reminders.mjs [--shots <dir>]
 *
 * A laptop is logged with its serial number and invoice left for later, the reminders come due inside the
 * app (one really waits a minute), and every chat box is dictated to while waiting. The microphone is
 * scripted (see fake-voice.mjs).
 */
import { chromium } from "playwright-core";
import { openMira } from "./open-mira.mjs";
import { mkdirSync } from "node:fs";
import { fakeVoice } from "./fake-voice.mjs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const i = process.argv.indexOf("--shots");
const SHOTS = i > 0 ? process.argv[i + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
let step = 0;

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
const voice = await fakeVoice(context, BASE);
const page = await context.newPage();
const { hear, listening } = voice.on(page);
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
async function shot(name) {
  step += 1;
  await page.waitForTimeout(400);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png` });
  console.log(`  ✓ ${name}`);
}
const check = (ok, why) => { if (!ok) problems.push(why); };
const bubbles = page.locator("[role=log] li:has(> div)");
const reply = async (pattern, why) => { await bubbles.last().getByText(pattern).first().waitFor({ timeout: 15000 }).catch(async () => { throw new Error(`${why}: got "${(await bubbles.last().innerText()).slice(0, 200)}"`); }); };
async function tell(text) {
  const n = await bubbles.count();
  const box = page.getByLabel("Message Mira");
  await box.fill(text);
  await box.press("Enter");
  await page.waitForFunction((k) => document.querySelectorAll("[role=log] li:has(> div)").length >= k + 2, n, { timeout: 20000 });
  await page.waitForTimeout(150);
}
const alertCard = page.getByRole("alert", { name: "Reminder" });
/** Speak into a box: the words land in the box and are not sent. */
async function dictate(box, scope, words) {
  await scope.getByRole("button", { name: "Speak to type" }).click();
  await listening();
  await hear(words);
  await scope.getByRole("button", { name: "Writing down what you said" }).waitFor({ timeout: 4000 }).catch(() => undefined);
  await scope.getByRole("button", { name: "Speak to type" }).waitFor();
  check((await box.inputValue()).endsWith(words), `dictated "${words}", box has "${await box.inputValue()}"`);
}

try {
  console.log("sign up");
  await signUp(page, BASE, "reminders");

  console.log("a laptop, with some answers left for later");
  await openMira(page);
  await tell("log a 1 lakh laptop from HDFC card");
  await page.getByRole("group", { name: "Options" }).getByRole("button", { name: /Fixed Assets/ }).waitFor();
  await shot("fixed-assets-offered");
  await page.getByRole("group", { name: "Options" }).getByRole("button", { name: /Fixed Assets/ }).click();
  await reply(/brand/i, "asks the brand");
  await shot("asks-brand");
  await tell("Dell");
  await reply(/serial number/i, "asks the serial number");
  await tell("I don't remember, kindly remind me later");
  await reply(/When should I/i, "asks when");
  await shot("asks-when");
  await tell("in 5 seconds");
  check(!/I'll remind you/.test(await bubbles.last().innerText()), "a five second reminder was accepted");
  await tell("1 minute");
  const dueBy = Date.now() + 60_000;
  await reply(/invoice/i, "moves on to the invoice");
  await page.getByRole("button", { name: /Attach the invoice/ }).waitFor();
  await shot("asks-invoice");
  await tell("log it for now, remind me to upload the invoice after 5.5 hr, I don't have it handy now");
  if (await page.getByRole("group", { name: "Quick replies" }).getByRole("button", { name: /Yes, save it/ }).count()) await tell("yes");
  await page.getByRole("article").getByText("Posted to the ledger.").waitFor();
  await shot("logged-with-reminders");
  await page.keyboard.press("Escape");

  console.log("the reminders page");
  await page.goto(`${BASE}/reminders`);
  await page.getByText(/Upload the invoice for/).waitFor();
  await page.getByText(/serial number for/).waitFor();
  const title = page.getByLabel("Remind me to");
  await dictate(title, page.locator("main"), "call the CA about GST");
  await page.getByLabel("When", { exact: true }).fill("yesterday at 5 pm");
  await page.getByRole("button", { name: "Set reminder" }).click();
  await page.locator("main").getByRole("alert").first().waitFor();
  await shot("a-time-in-the-past-is-refused");
  await page.getByLabel("When", { exact: true }).fill("kal subah 10 baje");
  await page.getByRole("button", { name: "Set reminder" }).click();
  await page.getByText(/Tomorrow, 10:00/).first().waitFor();
  await shot("reminders-page");

  console.log("speak to type: customise dashboard, workflows, Mira");
  await page.goto(`${BASE}/home`);
  await page.getByRole("button", { name: /Customise/ }).first().click();
  const layout = page.getByLabel("What should change?");
  await layout.fill("please");
  await dictate(layout, page.getByRole("dialog"), "make it compact");
  check(await layout.inputValue() === "please make it compact", "dictation replaced what was typed");
  await shot("dictate-dashboard");
  await page.getByRole("dialog").getByRole("button", { name: "Speak to type" }).click();
  await listening();
  await layout.press("Enter");
  await page.waitForFunction(() => !window.__micOpen(), null, { timeout: 5000 });
  check(await layout.inputValue() === "", "sending while listening put the text back");
  await page.keyboard.press("Escape");
  await page.goto(`${BASE}/workflows`);
  await page.getByRole("button", { name: /New workflow/ }).first().click();
  await dictate(page.getByLabel("What should happen?"), page.getByRole("dialog"), "when a bill is posted tell me");
  await shot("dictate-workflow");
  await page.keyboard.press("Escape");
  await page.goto(`${BASE}/copilot`);
  await page.getByRole("button", { name: "Voice settings" }).click();
  await page.getByRole("switch", { name: "Let me check my words first" }).click();
  await shot("voice-settings");
  await page.getByRole("button", { name: "Voice settings" }).click();
  const before = await bubbles.count();
  await page.getByRole("button", { name: "Speak", exact: true }).click();
  await listening();
  await hear("what is my cash balance");
  await page.waitForFunction(() => document.querySelector('[aria-label="Message Mira"]')?.value === "what is my cash balance", null, { timeout: 8000 });
  check(await bubbles.count() === before, "check-first sent the words");
  await shot("mira-check-first");

  console.log("the reminder comes due inside the app");
  await alertCard.waitFor({ timeout: Math.max(10_000, dueBy - Date.now() + 20_000) });
  check(Date.now() >= dueBy - 3000, "the reminder came early");
  await alertCard.getByText(/serial number/).waitFor();
  await shot("due");
  await alertCard.getByRole("button", { name: /Snooze/ }).click();
  await page.getByLabel("When should I remind you?").fill("next blue moon");
  await page.getByRole("button", { name: "Set", exact: true }).click();
  await page.locator("[data-radix-popper-content-wrapper]").getByRole("alert").waitFor();
  await shot("snooze");
  await page.keyboard.press("Escape");
  await alertCard.getByRole("button", { name: "Answer now" }).click();
  await reply(/serial number/i, "the reminder asks its question again");
  await tell("5CG1234XYZ");
  await reply(/Saved/, "serial saved");
  await page.getByText("5CG1234XYZ").last().waitFor();
  await shot("answered");

  console.log("the invoice, uploaded later");
  await page.goto(`${BASE}/reminders`);
  await page.getByRole("button", { name: "Upload the invoice", exact: true }).click();
  const invoice = page.getByLabel("Invoice file");
  await invoice.setInputFiles({ name: "dell.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n") });
  await page.getByRole("article").getByText("dell.pdf").waitFor();
  await shot("invoice-filed");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /^Done: Call the CA/ }).click();
  await page.getByText("Nothing to remember right now").waitFor();
  await shot("all-done");

  console.log("sarvam speak-to-type (stubbed), dark and on a phone");
  let clips = 0;
  await page.route("**/assistant/transcribe", (route) => { clips += 1; return route.fulfill({ json: { text: "Upload the rent agreement." } }); });
  await page.setViewportSize({ width: 375, height: 812 });
  await page.evaluate(() => window.localStorage.setItem("koshai.theme", "dark"));
  await page.reload();
  await page.getByRole("button", { name: "Speak to type" }).click();
  await page.getByRole("button", { name: "Stop listening" }).waitFor();
  await hear("Upload the rent agreement.");
  await page.waitForTimeout(1200);
  await page.getByRole("button", { name: "Stop listening" }).click().catch(() => undefined); // it may have stopped by itself
  await page.waitForFunction(() => document.querySelector("main input")?.value === "Upload the rent agreement.", null, { timeout: 8000 });
  check(clips === 1, `expected one clip, sent ${clips}`);
  await page.getByLabel("When", { exact: true }).fill("50 min");
  await page.getByRole("button", { name: "Set reminder" }).click();
  await page.locator("main").getByText("Upload the rent agreement.").waitFor();
  check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "the page scrolls sideways on a phone");
  await shot("phone");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n")[0]}`);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/failure.png` }).catch(() => undefined);
} finally {
  await browser.close();
}

if (problems.length) {
  console.error("\nFAILED:\n" + problems.map((p) => `  - ${p}`).join("\n"));
  process.exit(1);
}
console.log("\nreminders e2e passed");
