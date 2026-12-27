/**
 * Money screens end to end, in a real browser, against a running stack:
 *
 *   node e2e/money.mjs [--shots <dir>]
 *
 * Founder signs up; adds a GST-registered vendor with a TDS section; records a bill and submits
 * it (GST split and TDS with its rule badge appear); pays it; adds a customer, invoices them and
 * records the receipt; checks both agings tie to the ledger; adds a card, imports a CSV statement
 * (column mapping asked for), and books one transaction as an expense.
 */
import { chromium } from "playwright-core";
import { mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : null; };
const SHOTS = arg("--shots");
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const stamp = Date.now();
const problems = [];
let step = 0;

const browser = await chromium.launch({ channel: "chrome", headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await ctx.newPage();
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|410|422|423)/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
async function shot(name) {
  step += 1;
  await page.waitForTimeout(450);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png`, fullPage: true });
  console.log(`  ✓ ${name}`);
}
const dialog = () => page.getByRole("dialog").last();

try {
  console.log("sign up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Meera Rao");
  await page.getByLabel("Email", { exact: true }).fill(`money-${stamp}@example.com`);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Rao Robotics Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("vendor");
  await page.goto(`${BASE}/payables?tab=vendors`);
  await page.getByRole("button", { name: "Add vendor" }).click();
  await dialog().getByLabel("Name", { exact: true }).fill("Acme Cloud Pvt Ltd");
  await dialog().getByLabel("GSTIN").fill("29AAACA1234C1ZC");
  // A plain text box until the list of sections arrives, then a dropdown.
  await dialog().locator("select option[value=professional_fees]").waitFor({ state: "attached" });
  await dialog().getByLabel("Usual TDS section").selectOption("professional_fees");
  await dialog().getByRole("button", { name: "Add vendor" }).click();
  await page.getByText("Acme Cloud Pvt Ltd").first().waitFor();
  await page.keyboard.press("Escape");
  await shot("vendors");

  console.log("bill → submit → TDS shown");
  await page.goto(`${BASE}/payables`);
  await page.getByRole("button", { name: "New bill" }).click();
  await dialog().getByLabel("Vendor", { exact: true }).selectOption({ label: "Acme Cloud Pvt Ltd · 29AAACA1234C1ZC" });
  await dialog().getByLabel("Vendor's invoice no.").fill("AC-1001");
  await dialog().getByLabel("Line 1 description").fill("Platform engineering retainer");
  await dialog().getByLabel("Line 1 rate").fill("100000");
  const acct = dialog().getByLabel("Line 1 account");
  const fees = await acct.locator("option").evaluateAll((os) => os.find((o) => /Professional/i.test(o.textContent ?? ""))?.value);
  await acct.selectOption(fees);
  const gst = dialog().getByLabel("Line 1 GST rate");
  if ((await gst.evaluate((el) => el.tagName)) === "SELECT") await gst.selectOption("1800"); else await gst.fill("18");
  await dialog().getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();
  await page.getByText("TDS to deduct").waitFor();
  await page.getByText(/unverified/).first().waitFor();
  await shot("bill-posted");

  console.log("pay the bill");
  await page.getByRole("button", { name: "Pay", exact: true }).click();
  await dialog().getByRole("button", { name: "Record payment" }).click();
  await page.getByText(/Payment posted|Sent for approval/).first().waitFor();
  await page.keyboard.press("Escape");
  await page.goto(`${BASE}/payables?tab=aging`);
  await page.getByText(/Ties to the ledger|Off by/).first().waitFor();
  if (await page.getByText(/Off by/).count()) problems.push("AP aging does not tie to the ledger");
  await shot("ap-aging");

  console.log("customer → invoice → receipt");
  await page.goto(`${BASE}/receivables?tab=customers`);
  await page.getByRole("button", { name: "Add customer" }).click();
  await dialog().getByLabel("Name", { exact: true }).fill("Globex Retail LLP");
  await dialog().getByLabel("State").selectOption("KA");
  await dialog().getByRole("button", { name: "Add customer" }).click();
  await page.getByText("Globex Retail LLP").first().waitFor();
  await page.keyboard.press("Escape");
  await page.goto(`${BASE}/receivables`);
  await page.getByRole("button", { name: "New invoice" }).click();
  await dialog().getByLabel("Customer").selectOption({ label: "Globex Retail LLP" });
  await dialog().getByLabel("Line 1 description").fill("Robot arm calibration");
  await dialog().getByLabel("Line 1 rate").fill("50000");
  await dialog().getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();
  await page.getByRole("button", { name: "Record receipt" }).click();
  await dialog().getByRole("button", { name: "Record receipt" }).click();
  await page.getByText(/Receipt posted|Sent for approval/).first().waitFor();
  await page.keyboard.press("Escape");
  await page.goto(`${BASE}/receivables?tab=aging`);
  await page.getByText(/Ties to the ledger|Off by/).first().waitFor();
  if (await page.getByText(/Off by/).count()) problems.push("AR aging does not tie to the ledger");
  await shot("ar-aging");

  console.log("card → statement import → expense");
  await page.goto(`${BASE}/cards`);
  await page.getByRole("button", { name: "Add card" }).click();
  await dialog().getByLabel("Nickname").fill("Founder card");
  await dialog().getByLabel("Last four digits").fill("4321");
  await dialog().getByLabel("Issuer").fill("Acme Bank");
  await dialog().getByRole("button", { name: "Add card" }).click();
  await page.getByText("•••• 4321").first().waitFor();
  const d = new Date(); const dd = `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")}/${d.getFullYear()}`;
  const csv = join(tmpdir(), `stmt-${stamp}.csv`);
  writeFileSync(csv, `Txn Dt;Narrative;Dr Amt;Cr Amt\n${dd};AMAZON WEB SERVICES;12345.50;\n${dd};NOTION LABS;800.00;\n`);
  await page.getByRole("button", { name: "Actions" }).click();
  await page.getByRole("menuitem", { name: /Import statement/ }).click();
  await dialog().locator("input[type=file]").setInputFiles(csv);
  await dialog().getByRole("button", { name: "Import" }).click();
  await dialog().getByText("The columns were not recognised").waitFor();
  await dialog().getByLabel("Date", { exact: true }).selectOption("Txn Dt");
  await dialog().getByLabel("Description").selectOption("Narrative");
  await dialog().getByLabel(/Debit/).selectOption("Dr Amt");
  await dialog().getByLabel(/Credit \(refunds/).selectOption("Cr Amt");
  await dialog().getByRole("button", { name: "Import" }).click();
  await page.getByText("Statement imported").waitFor();
  await dialog().getByRole("button", { name: "Done" }).click();
  await page.getByRole("tab", { name: "Reconciliation" }).click();
  await page.getByText("NOTION LABS").waitFor();
  await page.getByRole("row", { name: /NOTION LABS/ }).getByRole("button", { name: "Expense" }).click();
  await dialog().getByLabel("Expense account").selectOption({ index: 1 });
  await dialog().getByRole("button", { name: "Submit" }).click();
  await page.getByText("Expense submitted").waitFor();
  await shot("card-reconcile");

  if (problems.length) { console.error("problems:\n" + problems.join("\n")); process.exitCode = 1; }
  else console.log("money e2e passed");
} catch (error) {
  console.error(error);
  if (problems.length) console.error("problems:\n" + problems.join("\n"));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/money-failure.png`, fullPage: true }).catch(() => undefined);
  process.exitCode = 1;
} finally {
  await browser.close();
}
