/**
 * Expense claims and one-time pay against a running stack:  node e2e/people.mjs [--shots <dir>]
 *
 * An empty workspace claims nothing about its money. A draft claim is changed, its receipt comes
 * back as it was sent, and the claim is deleted. A one-time item survives a change to attendance.
 */
import { chromium } from "playwright-core";
import { mkdirSync, readFileSync } from "node:fs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const problems = [];

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await context.newPage();
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
const check = (ok, what) => { if (!ok) problems.push(what); };
const dialog = () => page.getByRole("dialog").last();
async function shot(name) {
  await page.waitForTimeout(450);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/people-${name}.png` });
  console.log(`  ✓ ${name}`);
}

try {
  await signUp(page, BASE, "people");
  await page.getByText("Tell Mira what you spent or earned").waitFor();
  const home = await page.locator("main").innerText();
  check(!/cash positive|not burning|₹0/i.test(home), "an empty workspace still shows figures");
  await shot("home-empty");

  await page.goto(`${BASE}/people`);
  await page.getByRole("button", { name: /New claim|New expense claim/ }).first().click();
  await dialog().getByLabel("What was it for").fill("Client visit");
  await dialog().getByLabel("Line 1 description").fill("Cab");
  await dialog().getByLabel("Line 1 amount", { exact: true }).fill("450");
  await dialog().getByRole("button", { name: /Save/ }).click();
  await page.getByRole("button", { name: "Change", exact: true }).waitFor();
  await page.locator('input[type="file"]').setInputFiles({ name: "cab.png", mimeType: "image/png", buffer: PNG });
  await page.getByRole("button", { name: "Download receipt" }).waitFor();
  await page.getByRole("button", { name: "Change", exact: true }).click();
  check(await dialog().getByLabel("What was it for").inputValue() === "Client visit", "the claim was not filled in for changing");
  await dialog().getByLabel("Line 1 amount", { exact: true }).fill("475");
  await shot("claim-change");
  await dialog().getByRole("button", { name: /Save/ }).click();
  await page.getByText("₹475.00").first().waitFor();
  const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download receipt" }).click()]);
  check(file.suggestedFilename() === "cab.png", `receipt came back as ${file.suggestedFilename()}`);
  check(readFileSync(await file.path()).equals(PNG), "the receipt changed on the way");
  await shot("claim");
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await page.getByRole("button", { name: "Delete claim" }).click();
  await page.getByText("Claim deleted").waitFor();

  await page.goto(`${BASE}/payroll`);
  await page.getByRole("button", { name: "Add employee" }).click();
  await dialog().getByLabel("Full name").fill("Meera Nair");
  await dialog().getByLabel("Employee code").fill("E001");
  await dialog().getByRole("button", { name: "Add employee" }).click();
  await page.getByRole("button", { name: "Revise salary" }).click();
  await dialog().getByLabel("Component 1 monthly amount").fill("50000");
  await dialog().getByRole("button", { name: "Save revision" }).click();
  await page.getByText("Monthly gross from").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "New run" }).first().click();
  await dialog().getByRole("button", { name: "Create run" }).click();
  const inputs = page.getByRole("button", { name: "Attendance & one-time pay" });
  await inputs.click();
  await dialog().getByRole("button", { name: "One-time item" }).click();
  check(await dialog().getByLabel(/^One-time component/).inputValue() === "VARIABLE", "a new item must start as variable pay");
  await dialog().getByLabel(/^Amount for/).fill("5000");
  await dialog().getByLabel(/^Note for/).fill("Festival bonus");
  await shot("one-time-pay");
  await page.setViewportSize({ width: 320, height: 640 });
  check(await page.evaluate(() => document.documentElement.scrollWidth <= 320), "the page scrolls sideways at 320 px");
  await shot("one-time-pay-320");
  await page.setViewportSize({ width: 1440, height: 900 });
  await dialog().getByRole("button", { name: "Save", exact: true }).click();
  await inputs.click();
  await dialog().getByLabel(/^Loss-of-pay days/).fill("1");
  await dialog().getByRole("button", { name: "Save", exact: true }).click();
  await inputs.click();
  check(await dialog().getByLabel(/^Note for/).inputValue() === "Festival bonus", "changing attendance lost the one-time item");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n").slice(0, 3).join(" ")}`);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/people-failure.png` }).catch(() => undefined);
} finally {
  await browser.close();
}

if (problems.length) {
  console.error("\nFAILED:\n" + problems.map((p) => `  - ${p}`).join("\n"));
  process.exit(1);
}
console.log("\npeople test passed");
