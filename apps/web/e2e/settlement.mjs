/**
 * Full-and-final settlement flow end to end against a running stack (API on :8000, web on :3000):
 *
 *   node e2e/settlement.mjs [--shots <dir>]
 *
 * Signs up a solo founder, adds an employee with a salary structure, previews and saves a
 * settlement on the Leaving tab, submits it (seeing it approved and posted), and marks it paid.
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const shotsArg = process.argv.indexOf("--shots");
const SHOTS = shotsArg > 0 ? process.argv[shotsArg + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

const email = `fnf-${Date.now()}@example.com`;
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
  await page.waitForTimeout(450);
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
async function handleStepUpIfAsked(secret) {
  const prompt = page.getByText("Confirm it's you");
  const asked = await prompt.waitFor({ state: "visible", timeout: 2000 }).then(() => true).catch(() => false);
  if (asked) {
    await typeCode(await freshCode(secret));
    await prompt.waitFor({ state: "hidden" });
  }
}

try {
  console.log("sign up and onboard");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();

  await page.getByText("Scan this code with the app").waitFor();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle");
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await typeCode(await freshCode(secret));
  await page.getByText("Save these recovery codes now").waitFor();
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();

  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  await page.waitForLoadState("networkidle");

  console.log("add employee and salary");
  await page.goto(`${BASE}/payroll`);
  await page.getByRole("button", { name: "Add employee" }).click();
  let dialog = page.getByRole("dialog");
  await dialog.getByLabel("Full name").fill("Meera Nair");
  await dialog.getByLabel("Employee code").fill("E001");
  await dialog.getByRole("button", { name: "Add employee" }).click();
  await page.getByRole("button", { name: "Revise salary" }).waitFor();
  await shot("employee-added");

  await page.getByRole("button", { name: "Revise salary" }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Component 1 monthly amount").fill("50000");
  await dialog.getByRole("button", { name: "Save revision" }).click();
  await page.getByText("Monthly gross from").waitFor();
  await shot("employee-salary");
  await page.keyboard.press("Escape");

  console.log("preview and save settlement");
  await page.getByRole("tab", { name: "Leaving" }).click();
  await page.waitForURL("**/payroll?tab=settlements");
  await page.getByText("No leaving settlements yet").waitFor();
  await page.getByRole("button", { name: "Settle a leaver" }).first().click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Employee").selectOption({ label: "Meera Nair (E001)" });
  await dialog.getByLabel("Reason for leaving").selectOption("resignation");
  await dialog.getByLabel("Leave to encash (days)").fill("5");
  await dialog.getByRole("button", { name: "Work it out" }).click();
  await dialog.getByText("Worked-out figures").waitFor();
  await dialog.getByText("Net payable").waitFor();
  await shot("settlement-preview");

  await dialog.getByRole("button", { name: "Save settlement" }).click();
  await page.getByRole("heading", { name: /Settlement — Meera Nair/ }).waitFor();
  await shot("settlement-saved");

  console.log("submit and see approved");
  await page.getByRole("button", { name: "Submit for approval" }).click();
  await handleStepUpIfAsked(secret);
  await page.getByText("Approved and posted", { exact: true }).waitFor();
  await page.getByRole("button", { name: "View settlement journal" }).waitFor();
  await shot("settlement-approved");

  console.log("pay settlement");
  await page.getByRole("button", { name: "Mark paid" }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Mark paid" }).click();
  await handleStepUpIfAsked(secret);
  await page.getByText(/The employee is now marked as exited/).waitFor();
  await page.getByRole("button", { name: "View payment entry" }).waitFor();
  await shot("settlement-paid");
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
console.log("\nsettlement test passed");
