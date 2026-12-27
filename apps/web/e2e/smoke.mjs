/**
 * End-to-end smoke test against a running stack (API on :8000, web on :3000):
 *
 *   node e2e/smoke.mjs [--shots <dir>]
 *
 * Drives the system Chrome through the real product: sign-up, authenticator enrolment,
 * recovery codes, workspace onboarding, posting a journal entry, verifying the hash chain,
 * sign-out, and sign-in with password + TOTP. Fails loudly on any console error or CSP violation.
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const shotsArg = process.argv.indexOf("--shots");
const SHOTS = shotsArg > 0 ? process.argv[shotsArg + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

const email = `e2e-${Date.now()}@example.com`;
const password = "seven purple ledgers hum at dawn";
const problems = [];
let step = 0;

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await context.newPage();
page.on("console", (msg) => {
  if (msg.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(msg.text())) problems.push(`console: ${msg.text()}`);
});
page.on("pageerror", (err) => problems.push(`pageerror: ${err.message}`));

async function shot(name) {
  step += 1;
  await page.waitForTimeout(450); // let enter animations settle so screenshots are representative
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png` });
  console.log(`  ✓ ${name}`);
}
async function typeCode(code) {
  await page.getByLabel(/6-digit code/).fill(code);
}
async function freshCode(secret) {
  // Wait for the next 30 s window when the current code was already used (replay protection).
  const used = freshCode.last === Math.floor(Date.now() / 30000);
  if (used) await page.waitForTimeout(30000 - (Date.now() % 30000) + 300);
  freshCode.last = Math.floor(Date.now() / 30000);
  return totp(secret);
}

try {
  console.log("sign up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await shot("signup");
  await page.getByRole("button", { name: /Continue/ }).click();

  console.log("authenticator enrolment");
  await page.getByText("Scan this code with the app").waitFor();
  await page.getByRole("img", { name: /QR code/ }).waitFor();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await shot("totp-setup");
  await typeCode(await freshCode(secret));
  await page.getByText("Save these recovery codes now").waitFor();
  const recovery = await page.locator("ul li.code").allInnerTexts();
  if (recovery.length !== 10) throw new Error(`expected 10 recovery codes, saw ${recovery.length}`);
  await shot("recovery-codes");
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();

  console.log("onboarding");
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await shot("onboarding");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  await page.waitForLoadState("networkidle");
  await shot("home");

  console.log("journal");
  await page.goto(`${BASE}/ledger`);
  await page.getByText("Your ledger is empty").waitFor();
  await shot("ledger-empty");
  await page.getByRole("button", { name: "New entry" }).first().click();
  await page.getByLabel("Narration", { exact: true }).fill("Founder capital introduced");
  await page.getByLabel("Line 1 account").selectOption({ label: "1010 · Primary Bank Account" });
  await page.getByLabel("Line 1 debit").fill("500000");
  await page.getByLabel("Line 2 account").selectOption({ label: "3000 · Share Capital / Owner's Capital" });
  await page.getByLabel("Line 2 credit").fill("500000");
  await page.getByText(/Balanced · ₹5,00,000.00/).waitFor();
  await shot("journal-form");
  await page.getByRole("button", { name: "Post entry" }).click();
  await page.getByText("Sealed in the hash chain").waitFor();
  await shot("journal-entry");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Verify chain" }).click();
  await page.getByText("Ledger verified").waitFor();
  await shot("ledger-verified");

  console.log("kosh window");
  await page.getByRole("button", { name: "Ask Mira" }).first().click();
  await page.getByLabel("Message Mira").waitFor();
  await shot("kosh-window");
  await page.keyboard.press("Escape");

  console.log("sign out, then sign in with password + TOTP");
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitem", { name: /^Sign out On this/ }).click();
  await page.waitForURL("**/login**");
  await page.goto(`${BASE}/ledger`);
  await page.waitForURL("**/login?next=%2Fledger");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByText("Enter your code").waitFor();
  await shot("login-totp");
  await typeCode("000000");
  await page.getByText(/not right/).waitFor();
  await typeCode(await freshCode(secret));
  await page.waitForURL("**/ledger");
  await page.getByText("Founder capital introduced").waitFor();
  await shot("signed-in-again");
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
console.log("\nsmoke test passed");
