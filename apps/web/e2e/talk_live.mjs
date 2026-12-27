/**
 * One real call to the Sarvam Voice Agent from a payment link. SPENDS CREDITS: ₹3.50 a minute.
 *
 *   node e2e/talk_live.mjs --mic customer.wav
 *
 * customer.wav plays as the customer's microphone. Needs the KOSHAI_SARVAM_TALK_* settings.
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const mic = process.argv[process.argv.indexOf("--mic") + 1];
const problems = [];
const check = (ok, what) => { console.log(`  ${ok ? "✓" : "✗"} ${what}`); if (!ok) problems.push(what); };
const watch = (page, who) => {
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|410|422)/.test(m.text())) problems.push(`${who} console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`${who} pageerror: ${e.message}`));
};
const shot = (page, name) => (SHOTS ? page.waitForTimeout(400).then(() => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true })) : null);

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${mic}%noloop`, "--autoplay-policy=no-user-gesture-required"] });
const founder = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await founder.newPage();
page.setDefaultTimeout(12_000);
watch(page, "founder");
const dialog = () => page.getByRole("dialog").last();

async function customer(link, { width = 390, prepare } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 844 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
  const p = await ctx.newPage();
  p.setDefaultTimeout(12_000);
  watch(p, "customer");
  await prepare?.(p);
  await p.goto(link);
  return p;
}
async function newInvoice(rupees) {
  await page.goto(`${BASE}/receivables`);
  await page.getByRole("button", { name: "New invoice" }).click();
  await dialog().getByLabel("Customer").selectOption({ label: "Globex Retail LLP" });
  await dialog().getByLabel("Line 1 description").fill("Robot arm calibration");
  await dialog().getByLabel("Line 1 rate").fill(String(rupees));
  await dialog().getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();
}
async function askLink(language, note) {
  await page.getByRole("button", { name: "Ask when they will pay" }).click();
  if (language) await dialog().getByLabel("Customer's language").selectOption(language);
  if (note) await dialog().getByLabel("Your own note").fill(note);
  await dialog().getByRole("button", { name: "Make the link" }).click();
  const text = await dialog().getByLabel("Message to send").inputValue();
  if (note) check(text.includes(note) && (await dialog().getByText(/could not be translated safely/).isVisible()), "without a translator the note goes as written, and it says so");
  if (language === "hi-IN") check(text.includes("भुगतान की तारीख") && text.includes("₹50,000"), "the message itself is in Hindi");
  return `${BASE}/talk${/#t=\S+/.exec(text)[0]}`;
}

try {
  console.log("founder signs up and invoices a customer");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Meera Rao");
  await page.getByLabel("Email", { exact: true }).fill(`talk-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle");
  await page.getByLabel(/6-digit code/).fill(totp((await page.locator("code").first().innerText()).replace(/\s/g, "")));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Rao Robotics Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  await page.goto(`${BASE}/receivables?tab=customers`);
  await page.getByRole("button", { name: "Add customer" }).click();
  await dialog().getByLabel("Name", { exact: true }).fill("Globex Retail LLP");
  await dialog().getByLabel("State").selectOption("KA");
  await dialog().getByRole("button", { name: "Add customer" }).click();
  await page.getByText("Globex Retail LLP").first().waitFor();

  console.log("a real call");
  await newInvoice(8000);
  const p = await customer(await askLink("en-IN"), { prepare: async (q) => {
    q.on("websocket", (ws) => {
      const seen = {}, t0 = Date.now();
      ws.on("framereceived", (f) => { try { const m = JSON.parse(String(f.payload)); seen[m.type] = (seen[m.type] ?? 0) + 1; const t = ((Date.now() - t0) / 1000).toFixed(0); if (m.type === "server.event.transcription") console.log(`    ${t}s ${m.role}: ${m.content}`); else if (seen[m.type] === 1) console.log(`    ${t}s [${m.type}]`); } catch { /* not ours */ } });
      ws.on("close", () => console.log("    closed", JSON.stringify(seen)));
    });
  } });
  await p.getByRole("button", { name: "Talk to Mira" }).click();
  await p.getByText("Mira is speaking").waitFor();
  check(true, "Mira picks up and speaks");
  await shot(p, "live-call");
  await p.getByText("Mira heard this day. Is it right?").waitFor({ timeout: 110_000 });
  check(/-01-05$/.test(await p.getByLabel("Day", { exact: true }).inputValue()), "the day she heard is 5 January");
  await shot(p, "live-heard");
} catch (error) {
  problems.push(String(error));
  if (SHOTS) for (const ctx of browser.contexts()) for (const q of ctx.pages()) await q.screenshot({ path: `${SHOTS}/live-fail-${Math.random().toString(36).slice(2, 6)}.png` }).catch(() => undefined);
}
await browser.close();
if (problems.length) { console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`); process.exit(1); }
console.log("\nThe real call works.");
