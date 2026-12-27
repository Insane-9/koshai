/**
 * Contracts end to end, in a real browser, against a running stack:
 *
 *   node e2e/contracts.mjs --api-log <path to the API's stdout log> [--shots <dir>]
 *
 * Founder signs up (password + TOTP), drafts an offer letter, sees a §27 bond clause blocked,
 * removes it, generates the final PDF and sends it. A separate, cookie-less browser context then
 * plays the candidate: opens the emailed link, confirms their email with the emailed code and
 * signs. Emails are read from the API log (the dev console mailer prints them).
 */
import { chromium } from "playwright-core";
import { mkdirSync, readFileSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : null; };
const API_LOG = arg("--api-log");
const SHOTS = arg("--shots");
if (!API_LOG) throw new Error("--api-log is required");
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

const stamp = Date.now();
const founderEmail = `ctr-${stamp}@example.com`;
const candidateEmail = `cand-${stamp}@example.com`;
const password = "seven purple ledgers hum at dawn";
const problems = [];
let step = 0;

function mails() {
  // structlog console renderer: one line per mail with to=… body=…
  return readFileSync(API_LOG, "utf8").split("\n").filter((l) => l.includes("mail.console"));
}
async function waitForMail(to, pattern, timeout = 15000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    const hit = mails().reverse().find((l) => l.includes(to) && pattern.test(l));
    if (hit) return hit.match(pattern);
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`no mail to ${to} matching ${pattern}`);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const watch = (page, who) => {
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|410|422)/.test(m.text())) problems.push(`${who} console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`${who} pageerror: ${e.message}`));
};
const founderCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await founderCtx.newPage();
watch(page, "founder");
async function shot(p, name) {
  step += 1;
  await p.waitForTimeout(450);
  if (SHOTS) await p.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png` });
  console.log(`  ✓ ${name}`);
}

try {
  console.log("founder signs up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(founderEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("draft an offer letter");
  await page.goto(`${BASE}/contracts`);
  await page.getByText("No contracts yet").waitFor();
  await shot(page, "contracts-empty");
  await page.getByRole("button", { name: "New contract" }).first().click();
  await page.getByLabel("Signer's full name").fill("Priya Nair");
  await page.getByLabel("Signer's email").fill(candidateEmail);
  await page.getByLabel("Designation").fill("Product Engineer");
  await page.getByLabel("Place of work").fill("Bengaluru");
  const inDays = (n) => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
  await page.getByLabel("Date of joining").fill(inDays(30));
  await page.getByLabel("Annual CTC").fill("1800000");
  await page.getByLabel("Notice period (days)").fill("30");
  await page.getByLabel("Offer valid until").fill(inDays(14));
  await page.getByRole("button", { name: "Add" }).click();
  await page.getByLabel("Clause 1 title").fill("Retention");
  await page.getByLabel("Clause 1 text").fill("The Employee cannot leave the company before 24 months of service.");
  await page.getByRole("button", { name: "Check these clauses" }).click();
  await page.getByText(/blocks sending/).first().waitFor();
  await shot(page, "bond-clause-blocked");
  await page.getByRole("button", { name: "Remove clause 1" }).click();
  await page.getByRole("button", { name: "Save draft" }).click();

  console.log("finalise and send");
  await page.getByText("No clause problems found").waitFor();
  await shot(page, "draft-sheet");
  await page.getByRole("button", { name: "Generate final PDF" }).click();
  await page.getByText("Document fingerprint (SHA-256)").waitFor();
  await page.getByRole("button", { name: "Send for signature" }).click();
  await page.getByText(/Waiting for Priya Nair/).waitFor();
  await shot(page, "sent");
  const link = (await waitForMail(candidateEmail, /(http\S+\/sign#t=[A-Za-z0-9_-]+)/))[1].replace(/^https?:\/\/[^/]+/, BASE);

  console.log("candidate signs in a separate, cookie-less browser");
  const candCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "en-IN", timezoneId: "Asia/Kolkata", isMobile: true });
  const cand = await candCtx.newPage();
  watch(cand, "candidate");
  await cand.goto(link);
  await cand.getByRole("heading", { name: /Offer letter/ }).waitFor();
  if (cand.url().includes("#")) problems.push("signing token was not removed from the address bar");
  await shot(cand, "signer-review");
  await cand.getByRole("button", { name: "Continue to sign" }).click();
  await cand.getByLabel("Your email").fill("someone-else@example.com");
  await cand.getByRole("button", { name: "Email me a code" }).click();
  await cand.getByText(/could not verify those details/).waitFor();
  await cand.getByLabel("Your email").fill(candidateEmail);
  await cand.getByRole("button", { name: "Email me a code" }).click();
  const code = (await waitForMail(candidateEmail, /one-time code is (\d{6})/))[1];
  await cand.getByLabel(/6-digit code/).fill(code);
  await cand.getByText("Type your full name").waitFor();
  await cand.getByRole("checkbox").check();
  await cand.getByLabel("Type your full name").fill("Priya Nair");
  await shot(cand, "signer-sign");
  await cand.getByRole("button", { name: "Sign document" }).click();
  await cand.getByText("Signed. Thank you.").waitFor();
  await shot(cand, "signer-done");

  console.log("founder sees the signature");
  await page.reload();
  await page.getByText("Signed by Priya Nair").waitFor();
  await page.getByRole("button", { name: "Completion certificate" }).waitFor();
  await shot(page, "founder-signed");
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
console.log("\ncontracts e2e passed");
