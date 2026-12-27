/**
 * One real voice note, put into Hindi by Sarvam Content Studio. SPENDS CREDITS: ₹40 a minute of speech.
 *
 *   node e2e/voice_note_live.mjs --mic founder.wav
 *
 * founder.wav, in English and 5 to 20 seconds long, plays as the founder's microphone.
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
const founder = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
// "Hey Mira" would open the pretend microphone early, and the file would already be partly played.
await founder.addInitScript(() => window.localStorage.setItem("koshai.kosh.wake", "0"));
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

  console.log("the founder speaks English to a Hindi-speaking customer");
  await newInvoice(50000);
  const link = await askLink("hi-IN");
  const note = page.getByRole("region", { name: "Your voice note" }).last();
  await note.getByRole("button", { name: "Record" }).click();
  await page.waitForTimeout(12_500);
  await note.getByRole("button", { name: /Stop/ }).click();
  await note.getByText(/This takes a minute/).waitFor();
  const from = Date.now();
  await note.getByText("Not on the link yet").waitFor({ timeout: 240_000 });
  console.log(`  ready after ${Math.round((Date.now() - from) / 1000)} s`);
  console.log(await note.innerText());
  await shot(page, "live-note");
  await note.getByRole("button", { name: "Put it on the link" }).click();
  await note.getByText("On the link", { exact: true }).waitFor();
  const them = await customer(link);
  const seconds = await them.locator("audio").evaluate((x) => new Promise((ok) => { if (x.duration > 0) ok(x.duration); x.onloadedmetadata = () => ok(x.duration); setTimeout(() => ok(0), 8000); }));
  check(seconds > 5, `the customer hears ${seconds.toFixed(1)} s`);
  await shot(them, "live-note-customer");
} catch (error) {
  problems.push(String(error));
  if (SHOTS) for (const ctx of browser.contexts()) for (const q of ctx.pages()) await q.screenshot({ path: `${SHOTS}/live-fail-${Math.random().toString(36).slice(2, 6)}.png` }).catch(() => undefined);
}
await browser.close();
if (problems.length) { console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`); process.exit(1); }
console.log("\nThe real voice note works.");
