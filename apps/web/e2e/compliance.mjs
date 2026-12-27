/**
 * Compliance screens end to end, in a real browser, against a running stack:
 *
 *   node e2e/compliance.mjs [--shots <dir>]
 *
 * Founder signs up; sets the compliance profile (GST registered, QRMP); marks the first due
 * filing as done with evidence; runs a hiring and a turnover what-if; opens a corpus provision
 * and records a CA confirmation, which asks for the authenticator code (step-up).
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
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
  await page.getByLabel("Your name").fill("Kavya Iyer");
  await page.getByLabel("Email", { exact: true }).fill(`compliance-${stamp}@example.com`);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  const signupCode = totp(secret);
  await page.getByLabel(/6-digit code/).fill(signupCode);
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Iyer Instruments Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("compliance profile");
  await page.goto(`${BASE}/compliance`);
  await page.getByText("What the calendar assumes").waitFor();
  await page.getByRole("button", { name: "Compliance profile" }).first().click();
  await dialog().getByLabel("Registered for GST").selectOption("yes");
  await dialog().getByLabel("GST filing frequency").selectOption("qrmp");
  await dialog().getByLabel("Deducts TDS").selectOption("yes");
  await dialog().getByRole("button", { name: "Save profile" }).click();
  await page.getByText("Compliance profile saved").waitFor();
  await page.getByText("Yes · QRMP").waitFor();
  await shot("calendar-with-profile");

  console.log("mark filed");
  const firstRow = page.getByRole("row").filter({ has: page.getByRole("button", { name: "Mark filed" }) }).first();
  const title = (await firstRow.locator("td").first().locator("div").first().innerText()).trim();
  await firstRow.getByRole("button", { name: "Mark filed" }).click();
  await dialog().getByLabel("Evidence").fill("Filed by our CA on the portal; acknowledgement emailed.");
  await dialog().getByLabel("Reference").fill(`ACK${stamp}`);
  await dialog().getByRole("button", { name: "Mark as filed" }).click();
  await page.getByText(/marked as filed/).waitFor();
  // An overdue filing leaves the list once done; an upcoming one shows "Filed".
  await page.waitForTimeout(600);
  const stillThere = await page.getByRole("row", { name: new RegExp(title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).filter({ has: page.getByRole("button", { name: "Mark filed" }) }).count();
  if (stillThere > 0) problems.push(`"${title}" still offers "Mark filed" after completion`);
  await shot("after-mark-filed");

  console.log("what if: hire");
  await page.getByRole("tab", { name: "What if" }).click();
  await page.waitForURL("**/compliance?tab=simulate");
  await page.getByLabel("People to hire").fill("4");
  await page.getByLabel("Monthly gross per person").fill("60000");
  await page.getByRole("button", { name: "Run scenario" }).click();
  await page.getByText("Monthly cost to company").waitFor();
  await page.getByText("Employer statutory cost per person, monthly").waitFor();
  await page.getByText("EPF (employer)").waitFor();
  await shot("simulate-hire");

  console.log("what if: turnover");
  await page.getByRole("radio", { name: "Turnover" }).click();
  await page.getByLabel("Annual turnover").fill("60000000");
  await page.getByRole("button", { name: "Run scenario" }).click();
  await page.getByText("Filings that change").waitFor();
  await shot("simulate-turnover");

  console.log("corpus attestation");
  await page.getByRole("tab", { name: "Regulatory corpus" }).click();
  await page.getByLabel("Search the corpus").fill("gratuity");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.waitForTimeout(500);
  await page.locator("tbody tr").first().locator("button").first().click();
  await dialog().getByText("Reviews by your CA").waitFor();
  await dialog().getByLabel("Chartered Accountant").fill("CA Ramesh Kulkarni");
  await dialog().getByLabel("ICAI membership no.").fill("123456");
  await dialog().getByRole("button", { name: "Confirm provision" }).click();
  // Step-up: a code from a later 30-second window than the one used at sign-up.
  const stepUp = page.getByRole("dialog").filter({ hasText: "Confirm it" });
  if (await stepUp.waitFor({ timeout: 4000 }).then(() => true, () => false)) {
    let code = totp(secret);
    while (code === signupCode) { await page.waitForTimeout(1000); code = totp(secret); }
    await stepUp.getByLabel(/6-digit code/).fill(code);
  }
  await page.getByText("Provision confirmed").waitFor({ timeout: 15000 });
  await page.getByText("CA Ramesh Kulkarni").waitFor();
  await page.getByRole("dialog").getByText("Confirmed by your CA").first().waitFor();
  await shot("corpus-attested");

  if (problems.length) { console.error("problems:\n" + problems.join("\n")); process.exitCode = 1; }
  else console.log("compliance e2e passed");
} catch (error) {
  console.error(error);
  if (problems.length) console.error("problems:\n" + problems.join("\n"));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/compliance-failure.png`, fullPage: true }).catch(() => undefined);
  process.exitCode = 1;
} finally {
  await browser.close();
}
