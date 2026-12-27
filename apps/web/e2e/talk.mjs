/**
 * "Ask when they will pay", end to end in a real browser, against a running stack:
 *
 *   node e2e/talk.mjs [--shots <dir>]
 *
 * A founder makes payment links. Customers with no account and no cookies answer them: by picking a day, by talking
 * (Sarvam's side of the call is simulated here, so it costs nothing), by asking a question and by saying stop.
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const check = (ok, what) => { console.log(`  ${ok ? "✓" : "✗"} ${what}`); if (!ok) problems.push(what); };
const watch = (page, who) => {
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|410|422)/.test(m.text())) problems.push(`${who} console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`${who} pageerror: ${e.message}`));
};
const shot = (page, name) => (SHOTS ? page.waitForTimeout(400).then(() => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true })) : null);

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
const founder = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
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
  if (language === "hi-IN") check(text.includes("भुगतान की तारीख") && /₹(50|3),000/.test(text), "the message itself is in Hindi");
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

  console.log("a customer picks a day, in Hindi, on a phone");
  await newInvoice(50000);
  const first = await askLink("hi-IN", "Please pay half now");
  await shot(page, "01-message");
  const a = await customer(first);
  await a.getByRole("heading", { name: "आप कब भुगतान कर सकते हैं?" }).waitFor();
  check(!a.url().includes("#t="), "the secret leaves the address bar");
  check((await a.getByRole("button", { name: "मीरा से बात करें" }).count()) === 0, "no talk button while voice is not set up");
  check(await a.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "nothing runs off a phone screen");
  const go = a.locator("form button[type=submit]");
  check(await go.isDisabled(), "cannot confirm without a day");
  await shot(a, "02-hindi");
  await a.locator("form button[aria-pressed]").nth(2).click();
  await a.getByLabel("रकम").fill("99999999");
  check(await go.isDisabled(), "cannot promise more than is due");
  await a.getByLabel("रकम").fill("20000");
  await a.getByLabel("रकम").blur();
  await shot(a, "03-chosen");
  await go.click();
  await a.getByRole("heading", { name: "धन्यवाद" }).waitFor();
  const again = await customer(first);
  await again.getByText("You have already answered").waitFor();
  check(true, "an answered link says so");

  console.log("the founder adds their own voice");
  await newInvoice(3000);
  const spoken = await askLink("hi-IN");
  const note = () => page.getByRole("region", { name: "Your voice note" }).last();
  check(/Changing the language is not available/.test(await note().innerText()), "without Sarvam it offers only the customer's own language");
  await note().getByLabel("I will speak in").selectOption("hi-IN");
  await note().getByRole("button", { name: "Record" }).click();
  await note().getByRole("button", { name: /Stop · 4s/ }).click();
  await note().getByText("On the link", { exact: true }).waitFor();
  check(await note().locator("audio").evaluate((x) => new Promise((ok) => { if (x.duration > 3) ok(true); x.onloadedmetadata = () => ok(x.duration > 3); setTimeout(() => ok(false), 5000); })), "the recording plays back");
  const e = await customer(spoken);
  await e.getByRole("heading", { name: "Rao Robotics Private Limited का संदेश" }).waitFor();
  check(await e.locator("audio").evaluate((x) => new Promise((ok) => { if (x.duration > 3) ok(true); x.onloadedmetadata = () => ok(x.duration > 3); setTimeout(() => ok(false), 5000); })), "the customer hears it on the link");
  check((await e.getByText("AI ने").count()) === 0, "a voice AI did not touch is not called AI");
  await shot(e, "03b-voice");
  await e.close();

  console.log("in another language, nothing goes out before the founder agrees (Sarvam's side is simulated)");
  const id = await page.evaluate(() => performance.getEntriesByType("resource").map((r) => /talks\/([0-9a-f-]{36})\/voice/.exec(r.name)?.[1]).filter(Boolean).at(-1));
  let status = "working";
  const made = () => ({ note: { id: "n1", spoken: "en-IN", language: "hi-IN", seconds: 9, status, words: "नमस्ते, पाँच हज़ार रुपये", words_english: "Hello, five thousand rupees", heard_at: null }, can_dub: true, longest_seconds: 30 });
  await page.route(`**/talks/${id}/voice`, (route) => route.fulfill({ json: made() }));
  await page.route(`**/talks/${id}/voice/approve`, (route) => { status = "approved"; return route.fulfill({ json: made() }); });
  await page.goto(`${BASE}/receivables?invoice=${await page.evaluate(async (t) => (await (await fetch("/api/v1/commerce/invoices?limit=50")).json()).items.find((i) => i.total_minor === t).id, 300000)}`);
  await note().getByText(/in your voice. This takes a minute/).waitFor();
  status = "ready";
  await note().getByText("Hello, five thousand rupees").waitFor();
  check(await note().getByText("Not on the link yet").isVisible(), "it waits for the founder");
  await shot(page, "03c-check");
  await note().getByRole("button", { name: "Put it on the link" }).click();
  await note().getByText("On the link", { exact: true }).waitFor();
  const f = await customer(spoken, { prepare: (p) => p.route("**/talk/session", async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), voice_note: { seconds: 9, spoken: "en-IN", language: "hi-IN", words: "नमस्ते" } } }); }) });
  await f.getByText(/AI ने आपकी भाषा में/).waitFor();
  check(await f.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "the note fits a phone");
  await shot(f, "03d-dubbed");
  await f.getByRole("button", { name: "मूल आवाज़ सुनें" }).click();
  await f.getByText(/AI ने आपकी भाषा में/).waitFor({ state: "detached" });
  await f.close();

  console.log("a customer talks to Mira");
  await newInvoice(8000);
  const second = await askLink("en-IN");
  const got = { start: null, sound: 0, ended: false, url: "" };
  const b = await customer(second, { prepare: async (p) => {
    await p.route("**/talk/session", async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), voice: true } }); });
    await p.route("**/talk/call", (route) => route.fulfill({ json: { url: "wss://apps.sarvam.ai/call?sig=once", language_name: "English", variables: { amount_due: "₹8,000" }, seconds: 180 } }));
    await p.routeWebSocket(/apps\.sarvam\.ai/, (ws) => {
      got.url = ws.url();
      const say = (m) => ws.send(JSON.stringify(m));
      ws.onMessage((raw) => {
        const m = JSON.parse(raw);
        if (m.type === "client.action.interaction_start") {
          got.start = m;
          say({ type: "server.action.interaction_connected" });
          say({ type: "server.media.audio_chunk", status: "pending", audio_base64: Buffer.alloc(32000, 5).toString("base64") });
          say({ type: "server.event.transcription", role: "bot", content: "Hello, I am Mira, an AI assistant. When can you pay ₹8,000?" });
        }
        if (m.type === "client.media.audio_chunk") {
          got.sound += 1;
          if (got.sound === 40) { say({ type: "server.event.transcription", role: "user", content: "I will pay tomorrow" }); say({ nonsense: true }); ws.send("not json"); }
          if (got.sound === 80) say({ type: "server.action.interaction_end" });
        }
        if (m.type === "client.action.interaction_end") got.ended = true;
      });
    });
  } });
  await b.getByRole("button", { name: "Talk to Mira" }).click();
  await b.getByText("Mira is speaking").waitFor();
  await b.getByText("I will pay tomorrow").waitFor();
  await shot(b, "04-call");
  await b.getByText("Mira heard this day. Is it right?").waitFor();
  check(got.start?.initial_language_name === "English" && got.start.agent_variables.amount_due === "₹8,000", "Mira is told the language and what is on the invoice");
  check(/input_sample_rate=16000/.test(got.url) && /sig=once/.test(got.url), "the one-use address is kept whole");
  check(got.sound >= 80, "the microphone reaches Mira");
  await b.waitForTimeout(300);
  check(got.ended, "the call is closed");
  const tomorrow = new Date(Date.now() + 5.5 * 3600e3 + 86400e3).toISOString().slice(0, 10);
  check((await b.getByLabel("Day", { exact: true }).inputValue()) === tomorrow, "the day Mira heard is filled in, not sent");
  await shot(b, "05-heard");
  await b.locator("form button[type=submit]").click();
  await b.getByRole("heading", { name: "Thank you" }).waitFor();

  console.log("Mira does not pick up; the customer asks a question instead");
  await newInvoice(700);
  const third = await askLink("ta-IN");
  const c = await customer(third, { width: 320, prepare: (p) => p.route("**/talk/session", async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), voice: true } }); }) });
  await c.getByLabel("Language").selectOption("en-IN");
  await c.getByRole("button", { name: "Talk to Mira" }).click();
  await c.getByText("Mira could not pick up").waitFor();
  check(await c.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "fits the smallest phones");
  await c.getByRole("button", { name: "I have a question" }).click();
  await c.getByLabel("Write your question").fill("Please send the purchase order <b>number</b> நன்றி");
  await c.getByRole("button", { name: "Send" }).click();
  await c.getByRole("heading", { name: "Thank you" }).waitFor();

  console.log("a customer says stop");
  await newInvoice(900);
  const d = await customer(await askLink());
  await d.getByRole("button", { name: "Do not contact me again" }).click();
  await d.getByRole("button", { name: "Back" }).click();
  await d.getByRole("button", { name: "Do not contact me again" }).click();
  await d.getByRole("button", { name: "Send" }).click();
  await d.getByRole("heading", { name: "Thank you" }).waitFor();
  await newInvoice(1000);
  await page.getByRole("button", { name: "Ask when they will pay" }).click();
  await dialog().getByRole("button", { name: "Make the link" }).click();
  await page.getByText(/asked not to be contacted/).waitFor();
  check(true, "no more links for a customer who said stop");

  console.log("the founder sees the answers");
  await page.goto(`${BASE}/receivables?tab=promises`);
  await page.getByText("Has a question").waitFor();
  check((await page.locator("tbody tr").count()) === 4, "four answers");
  check(await page.getByText("Please send the purchase order <b>number</b>").first().isVisible(), "a question is shown as plain text");
  await page.route("**/note-in-english", (route) => route.fulfill({ json: { english: "Please send the purchase order number. Thank you." } }));
  await page.getByRole("button", { name: "Read in English" }).click();
  await page.getByText("Thank you.").waitFor();
  await shot(page, "06-promises");
  const bad = await customer(`${BASE}/talk`);
  await bad.getByText("This link is not valid").waitFor();
  check(true, "a link without its secret is refused politely");
} catch (error) {
  problems.push(String(error));
  if (SHOTS) for (const ctx of browser.contexts()) for (const p of ctx.pages()) await p.screenshot({ path: `${SHOTS}/fail-${Math.random().toString(36).slice(2, 6)}.png` }).catch(() => undefined);
}
await browser.close();
if (problems.length) { console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`); process.exit(1); }
console.log("\nPayment links work end to end.");
