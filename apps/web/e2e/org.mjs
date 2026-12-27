/**
 * Organisation screens end to end, in a real browser, against a running stack:
 *
 *   node e2e/org.mjs --api-log <path to the API's stdout log> [--shots <dir>]
 *
 * A founder signs up, walks every tab of /org (overview, people, structure, entities, roles),
 * adds an entity, a department with a cost centre beneath it, a position, and a custom role,
 * then invites a colleague. A second, cookie-less browser opens the emailed link, creates an
 * account and accepts; the founder then sees them listed. Emails are read from the API log.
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
const founderEmail = `org-${stamp}@example.com`;
const inviteeEmail = `mate-${stamp}@example.com`;
const password = "seven purple ledgers hum at dawn";
const problems = [];
let step = 0;

function mails() {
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
async function shot(p, name) {
  step += 1;
  await p.waitForTimeout(450);
  if (SHOTS) await p.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png`, fullPage: true });
  console.log(`  ✓ ${name}`);
}
async function signUp(page, name, email) {
  await page.getByLabel("Your name").fill(name);
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  return secret;
}

const founderCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const page = await founderCtx.newPage();
watch(page, "founder");

try {
  console.log("founder signs up");
  await page.goto(`${BASE}/signup`);
  await signUp(page, "Asha Verma", founderEmail);
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("overview");
  await page.goto(`${BASE}/org`);
  await page.getByText("Solo workspace").waitFor();
  await page.getByText("What changes when you add an approver").waitFor();
  await shot(page, "overview");

  console.log("entities: add one, open it");
  await page.getByRole("tab", { name: "Entities" }).click();
  await page.waitForURL("**/org?tab=entities");
  await page.getByRole("button", { name: "Add entity" }).click();
  const entityDialog = page.getByRole("dialog");
  await entityDialog.getByLabel("Name", { exact: true }).fill("Verma Labs LLP");
  await entityDialog.getByLabel("Legal form").selectOption("llp");
  await entityDialog.getByLabel("PAN").fill("AAJFV1234K");
  await entityDialog.getByRole("button", { name: "Create entity" }).click();
  await page.getByRole("cell", { name: /Verma Labs LLP/ }).waitFor();
  await page.getByRole("cell", { name: /Verma Labs LLP/ }).click();
  await page.getByText("AAJF").or(page.getByText(/•|\*|X{4}/)).first().waitFor();
  await shot(page, "entity-sheet");
  await page.keyboard.press("Escape");

  console.log("structure: department, cost centre beneath, lock it");
  await page.getByRole("tab", { name: "Structure" }).click();
  await page.waitForURL("**/org?tab=structure");
  await page.getByRole("button", { name: "Add unit" }).first().click();
  let dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Engineering");
  await dialog.getByLabel("Kind").selectOption("department");
  await dialog.getByRole("button", { name: "Add unit" }).click();
  await page.getByText("Engineering", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Actions for Engineering" }).click();
  await page.getByRole("menuitem", { name: /Add unit beneath/ }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Cloud Spend");
  await dialog.getByLabel("Kind").selectOption("cost_center");
  await dialog.getByRole("button", { name: "Add unit" }).click();
  await page.getByText("Cloud Spend", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Actions for Cloud Spend" }).click();
  await page.getByRole("menuitem", { name: /Lock for postings/ }).click();
  await page.getByText("locked", { exact: true }).waitFor();
  await shot(page, "structure-units");

  console.log("structure: a position held by the founder");
  await page.getByRole("radio", { name: "Positions & reporting" }).click();
  await page.waitForURL("**view=reporting**");
  await page.getByRole("button", { name: "New position" }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title").fill("Chief Executive");
  await dialog.getByLabel("Holder").selectOption({ index: 1 });
  await dialog.getByRole("button", { name: "Create" }).click();
  await page.getByText("Chief Executive", { exact: true }).waitFor();
  await shot(page, "structure-reporting");

  console.log("roles: a custom role");
  await page.getByRole("tab", { name: "Roles" }).click();
  await page.getByRole("button", { name: "New role" }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Payables clerk");
  await dialog.getByLabel("Filter permissions").fill("org.read");
  await dialog.getByRole("checkbox").nth(1).check();
  await dialog.getByRole("button", { name: "Create role" }).click();
  await page.getByRole("cell", { name: "Payables clerk", exact: true }).waitFor();
  await shot(page, "roles");

  console.log("people: invite a colleague");
  await page.getByRole("tab", { name: "People" }).click();
  await page.getByRole("cell", { name: /Asha Verma/ }).waitFor();
  await page.getByRole("button", { name: "Invite", exact: true }).first().click();
  dialog = page.getByRole("dialog");
  await dialog.getByLabel("Email").fill(inviteeEmail);
  await dialog.getByLabel("Role").selectOption("accountant");
  await dialog.getByRole("button", { name: "Send invitation" }).click();
  await page.getByRole("cell", { name: inviteeEmail }).waitFor();
  await shot(page, "people-invited");
  const link = (await waitForMail(inviteeEmail, /(http\S+\/invite\/accept\?token=[A-Za-z0-9_-]+)/))[1].replace(/^https?:\/\/[^/]+/, BASE);

  console.log("colleague opens the link in a fresh browser, signs up and accepts");
  const mateCtx = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
  const mate = await mateCtx.newPage();
  watch(mate, "invitee");
  await mate.goto(link);
  await mate.getByRole("heading", { name: /Join Verma Labs/ }).waitFor();
  if (mate.url().includes("token=")) problems.push("invite token left in the address bar");
  await shot(mate, "invite-preview");
  await mate.getByRole("button", { name: "Create an account" }).click();
  await mate.waitForURL("**/signup");
  await signUp(mate, "Ravi Iyer", inviteeEmail);
  await mate.getByRole("button", { name: /Continue to the invitation/ }).click();
  await mate.waitForURL("**/invite/accept");
  await mate.getByRole("button", { name: "Accept and join" }).click();
  await mate.waitForURL("**/home**");
  await shot(mate, "invitee-home");

  console.log("founder sees them in the team");
  await page.reload();
  await page.getByRole("cell", { name: /Ravi Iyer/ }).waitFor();
  await page.getByRole("cell", { name: /Ravi Iyer/ }).click();
  await page.getByRole("button", { name: /Limit, entities, end date/ }).waitFor();
  await shot(page, "member-sheet");

  if (problems.length) {
    console.error("problems:\n" + problems.join("\n"));
    process.exitCode = 1;
  } else {
    console.log("org e2e passed");
  }
} catch (error) {
  console.error(error);
  if (problems.length) console.error("problems:\n" + problems.join("\n"));
  await page.screenshot({ path: `${SHOTS ?? "."}/org-failure.png`, fullPage: true }).catch(() => undefined);
  process.exitCode = 1;
} finally {
  await browser.close();
}
