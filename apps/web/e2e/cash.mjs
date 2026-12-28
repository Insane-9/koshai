/**
 * "Will I have enough money?" and "Tell your whole day", in a real browser, against a running stack:
 *
 *   node e2e/cash.mjs [--shots <dir>]
 *
 * A founder with a bill coming and a late customer sees the day money runs out, asks the customer from that page, and the
 * customer's promise changes the plan. Then a whole day is told in one recording; Sarvam's answer is simulated, so it costs nothing.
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
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|410|422|503)/.test(m.text())) problems.push(`${who} console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`${who} pageerror: ${e.message}`));
};
const shot = (page, name) => (SHOTS ? page.waitForTimeout(400).then(() => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true })) : null);

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
const founder = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await founder.newPage();
page.setDefaultTimeout(7_000);
watch(page, "founder");
const dialog = () => page.getByRole("dialog").last();

async function customer(link, { width = 390, prepare } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 844 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
  const p = await ctx.newPage();
  p.setDefaultTimeout(7_000);
  watch(p, "customer");
  await prepare?.(p);
  await p.goto(link);
  return p;
}
const day = (n) => new Date(Date.now() + 5.5 * 3600e3 + n * 86400e3).toISOString().slice(0, 10);
async function newInvoice(rupees, on, due) {
  await page.goto(`${BASE}/receivables`);
  await page.getByRole("button", { name: "New invoice" }).click();
  await dialog().getByLabel("Customer").selectOption({ label: "Globex Retail LLP" });
  await dialog().getByLabel("Date", { exact: true }).fill(on);
  await dialog().getByLabel(/^Due/).fill(due);
  await dialog().getByLabel("Line 1 description").fill("Robot arm calibration");
  await dialog().getByLabel("Line 1 rate").fill(String(rupees));
  await dialog().getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();
}

try {
  console.log("founder signs up and invoices a customer");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Meera Rao");
  await page.getByLabel("Email", { exact: true }).fill(`cash-${Date.now()}@example.com`);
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

  console.log("a new business");
  await page.goto(`${BASE}/cash-plan`);
  await page.getByText("Nothing to plan yet").waitFor();
  check((await page.getByText(/You have enough/).count()) === 0, "an empty business is not told it has enough");
  await shot(page, "01-empty");

  console.log("a bill is coming, one customer is late");
  await newInvoice(60000, day(-40), day(-10));
  await newInvoice(100000, day(0), day(25));
  await page.goto(`${BASE}/payables?tab=vendors`);
  await page.getByRole("button", { name: "Add vendor" }).click();
  await dialog().getByLabel("Name", { exact: true }).fill("Acme Cloud Pvt Ltd");
  await dialog().getByLabel("State").selectOption("KA");
  await dialog().getByRole("button", { name: "Add vendor" }).click();
  await page.getByText("Acme Cloud Pvt Ltd").first().waitFor();
  await page.goto(`${BASE}/payables`);
  await page.getByRole("button", { name: "New bill" }).click();
  const vendor = dialog().getByLabel("Vendor", { exact: true });
  await vendor.selectOption(await vendor.locator("option", { hasText: "Acme" }).getAttribute("value"));
  await dialog().getByLabel("Vendor's invoice no.").fill("AC-77");
  await dialog().getByLabel(/^Due/).fill(day(12));
  await dialog().getByLabel("Line 1 description").fill("Motor parts");
  await dialog().getByLabel("Line 1 rate").fill("45000");
  const account = dialog().getByLabel("Line 1 account");
  await account.selectOption(await account.locator("option").evaluateAll((os) => os.find((o) => o.value && /Raw|Purchase|Professional|Material/i.test(o.textContent ?? ""))?.value));
  await dialog().getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();
  await page.waitForTimeout(800);

  await page.goto(`${BASE}/cash-plan`);
  await page.getByText(/Money runs short on/).waitFor();
  check(await page.getByText(/₹60,000 is late from customers and is not counted/).isVisible(), "late money is named and not counted");
  check((await page.getByText("Closes the gap").count()) > 0, "it says what closes the gap");
  await shot(page, "02-short");
  const chart = await page.locator("svg[role=img]").boundingBox();
  await page.mouse.move(chart.x + chart.width * 0.7, chart.y + chart.height / 2);
  await shot(page, "03-hover");
  for (const n of ["30 days", "90 days"]) { await page.getByRole("radio", { name: n }).click(); await page.getByText(/Money runs short on/).waitFor(); }

  console.log("the founder asks from the plan, the customer promises");
  await page.getByRole("button", { name: "Send a link" }).first().click();
  await dialog().getByRole("button", { name: "Make the link" }).click();
  const link = /#t=\S+/.exec(await dialog().getByLabel("Message to send").inputValue())[0];
  await shot(page, "04-link");
  const c = await customer(`${BASE}/talk${link}`);
  await c.getByLabel("Day", { exact: true }).fill(day(4));
  await c.locator("form button[type=submit]").click();
  await c.getByRole("heading", { name: "Thank you" }).waitFor();
  await page.goto(`${BASE}/cash-plan`);
  await page.getByText(/You have enough until/).waitFor();
  check(await page.getByText(/This needs customers to pay/).isVisible(), "it says the plan depends on customers paying");
  check(await page.getByText(/promised/i).first().isVisible(), "the promise is in the plan");
  await shot(page, "05-promised");
  await page.goto(`${BASE}/home`);
  await page.getByText("Will your money last?").first().waitFor();
  await page.getByText(/You have enough until/).waitFor();
  await shot(page, "06-home");

  console.log("phone and dark");
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto(`${BASE}/cash-plan`);
    await page.getByText(/You have enough until/).waitFor();
    check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `fits ${width} px`);
    await shot(page, `07-phone-${width}`);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${BASE}/cash-plan`);
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitemradio", { name: "Dark" }).click();
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => document.documentElement.classList.contains("dark"));
  await page.getByText(/You have enough until/).waitFor();
  await shot(page, "08-dark");

  console.log("tell the whole day");
  await page.route(/\/auth\/(me|session)$/, async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), ai_provider: "sarvam" } }); });
  let tries = 0;
  await page.route("**/capture/day", (route) => {
    tries += 1;
    if (tries === 1) return route.fulfill({ status: 503, contentType: "application/problem+json", json: { title: "Unavailable", status: 503, detail: "Mira could not listen just now." } });
    if (tries === 3) return route.fulfill({ json: { transcript: "The weather is good.", entries: [] } });
    return route.fulfill({ json: { transcript: "500 to Ramesh for tea, 12,000 rent by UPI, and something for petrol", entries: [
      { text: "Paid ₹500 to Ramesh for tea", sure: true }, { text: "Paid ₹12,000 office rent by UPI", sure: true }, { text: "Paid for petrol", sure: false }] } });
  });
  await page.goto(`${BASE}/capture`);
  await page.getByRole("button", { name: "Tell your whole day" }).click();
  await dialog().getByRole("button", { name: "Start talking" }).click();
  await dialog().getByText("Listening").waitFor();
  await page.waitForTimeout(2500);
  await shot(page, "09-recording");
  await dialog().getByRole("button", { name: "I am done" }).click();
  await dialog().getByRole("button", { name: "Read the same recording again" }).click();
  await dialog().getByRole("textbox", { name: "Entry 3" }).waitFor();
  check(true, "a failed reading does not lose the recording");
  check(await dialog().getByText(/Mira is not sure/).isVisible(), "an amount that was not heard is marked");
  await shot(page, "10-check");
  await dialog().getByRole("button", { name: "Remove entry 3" }).click();
  await dialog().getByRole("button", { name: "Add 2 to review" }).click();
  await page.getByText("2 entries added to review").waitFor();
  await page.getByText(/Ramesh/).first().waitFor();
  await shot(page, "11-review");
  await page.getByRole("button", { name: "Tell your whole day" }).click();
  await dialog().getByRole("button", { name: "Start talking" }).click();
  await page.waitForTimeout(2000);
  await dialog().getByRole("button", { name: "I am done" }).click();
  await dialog().getByText("No payments were found in what you said.").waitFor();
  check(true, "a day without payments says so");
} catch (error) {
  problems.push(String(error));
  if (SHOTS) for (const ctx of browser.contexts()) for (const p of ctx.pages()) await p.screenshot({ path: `${SHOTS}/fail-${Math.random().toString(36).slice(2, 6)}.png` }).catch(() => undefined);
}
await browser.close();
if (problems.length) { console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`); process.exit(1); }
console.log("\nCash plan and whole-day recording work end to end.");
