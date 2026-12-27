/**
 * Connecting accounts, end to end, against invented providers: nothing leaves this computer.
 * Start the API with `python scripts/dev.py --practice-logins --no-ai` first.
 *
 *   node e2e/connect.mjs [--shots <dir>] [--only <section,section>]
 *
 * Sections: gmail (two mailboxes), outlook (a client's mailbox, one needing admin approval, a declined
 * sign-in), razorpay (login), channel (any name, a statement with unknown columns, the same file twice),
 * record (a payment and a settlement into the books, ignore), card, manage (label, disconnect, sign in again),
 * callback (reused link, administrator's return, signed out).
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : null; };
const SHOTS = arg("--shots");
const ONLY = arg("--only")?.split(",") ?? null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const stamp = Date.now();
const email = `connect-${stamp}@example.com`;
const password = "seven purple ledgers hum at dawn";
const problems = [];
let step = 0;
let lastCode = "";

const browser = await chromium.launch({ channel: "chrome", headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", acceptDownloads: true });
const page = await ctx.newPage();
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(400|401|403|404|409|410|422|423|429)/.test(m.text())) problems.push(`${page.url()} console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`${page.url()} pageerror: ${e.message}`));
page.on("response", (r) => { if (r.status() >= 500) problems.push(`HTTP ${r.status()} ${r.request().method()} ${r.url()}`); });

async function shot(name) {
  step += 1;
  await page.waitForTimeout(400);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png`, fullPage: true });
  console.log(`  ✓ ${name}`);
}
const dialog = () => page.getByRole("dialog").last();
const toast = (text) => page.locator("[data-sonner-toast]").filter({ hasText: text }).first().waitFor({ timeout: 15000 });
/** A TOTP code from a 30-second window not used before (the server refuses replays). */
async function freshCode(secret) {
  let code = totp(secret);
  while (code === lastCode) { await page.waitForTimeout(1000); code = totp(secret); }
  lastCode = code;
  return code;
}
/** Answers the step-up dialog if it appears. */
async function stepUpIfAsked(secret) {
  const d = page.getByRole("dialog").filter({ hasText: "Confirm it" });
  if (await d.waitFor({ timeout: 3000 }).then(() => true, () => false)) await d.getByLabel(/6-digit code/).fill(await freshCode(secret));
}
const want = (s) => !ONLY || ONLY.includes(s);
async function section(name, fn) {
  if (!want(name)) return;
  console.log(name);
  try { await fn(); } catch (error) {
    problems.push(`[${name}] ${String(error).split("\n")[0]}`);
    console.error(`  ✗ ${name}: ${String(error).split("\n").slice(0, 3).join(" | ")}`);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/fail-${name}.png`, fullPage: true }).catch(() => undefined);
    if (process.env.TOUR_DEBUG) {
      const where = (await page.getByRole("dialog").count()) ? page.getByRole("dialog").last() : page.locator("main");
      console.error((await where.ariaSnapshot().catch(() => "")).split("\n").filter((l) => !/option "/.test(l)).slice(0, 140).join("\n"));
    }
    await page.keyboard.press("Escape").catch(() => undefined);
  }
}

let secret = "";
try {
  console.log("sign up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Menon");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(await freshCode(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Menon Machines Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  await shot("home");
} catch (error) {
  console.error("sign-up failed, nothing else can run:", error);
  await browser.close();
  process.exit(1);
}

const add = async (name) => {
  await page.goto(`${BASE}/integrations`);
  await page.getByRole("button", { name: "Add an account" }).first().click();
  await dialog().getByRole("button", { name }).first().click();
};
const tile = (name) => page.getByRole("group", { name, exact: true });
/** Through the provider's own page and back. `who` is the account to choose there, "" to cancel. */
const signIn = async (button, who) => {
  await dialog().getByRole("button", { name: button }).click();
  await stepUpIfAsked(secret);
  await page.waitForURL("**:9400/**", { timeout: 15000 });
  await page.getByText("Practice page.").waitFor();
  await page.getByRole("button", { name: who || "Cancel" }).click();
  await page.waitForURL("**/connect/callback**", { timeout: 15000 });
};
/** Reload until the background sync has shown up. */
const eventually = async (path, locator, tries = 12) => {
  for (let i = 0; i < tries; i += 1) {
    await page.goto(`${BASE}${path}`);
    if (await locator().waitFor({ timeout: 2500 }).then(() => true, () => false)) return;
  }
  throw new Error(`never appeared on ${path}: ${locator()}`);
};

await section("gmail", async () => {
  await page.goto(`${BASE}/integrations`);
  await page.getByText("Nothing connected yet").waitFor();
  await shot("empty");
  await page.getByRole("button", { name: "Add an account" }).first().click();
  await dialog().getByText("Automatic bank feed").waitFor();
  await shot("add-list");
  await dialog().getByRole("button", { name: /^Gmail/ }).click();
  await dialog().getByLabel(/Whose mailbox/).fill("Our company");
  await shot("gmail-form");
  await signIn("Sign in with Google", /asha@menonmachines/);
  await page.getByRole("heading", { name: /asha@menonmachines.example is connected/ }).waitFor();
  if (new URL(page.url()).search) throw new Error("the code stayed in the address bar");
  await shot("gmail-connected");
  await add(/^Gmail/);
  await signIn("Sign in with Google", /accounts@menonmachines/);
  await page.getByRole("heading", { name: /accounts@menonmachines.example is connected/ }).waitFor();
  await eventually("/integrations", () => tile("asha@menonmachines.example").getByText(/^[1-9]\d* financial/));
  await tile("accounts@menonmachines.example").waitFor();
  await eventually("/integrations?tab=messages", () => page.getByText("Invoice CH-2291 from CloudHost"));
  await page.getByText(/Held: possible fraud/).first().waitFor();
  if (await page.getByText("Trek photos").count()) throw new Error("personal mail was stored");
  await shot("financial-mail");
});

await section("outlook", async () => {
  await add(/^Outlook/);
  await dialog().getByLabel(/Whose mailbox/).fill("Client: Northwind");
  await signIn("Sign in with Microsoft", /northwind-client/);
  await page.getByRole("heading", { name: /northwind-client.example is connected/ }).waitFor();
  await add(/^Outlook/);
  await signIn("Sign in with Microsoft", /contoso-locked/);
  await page.getByRole("heading", { name: "Not connected" }).waitFor();
  await page.getByText("Approval link for their Microsoft 365 administrator").waitFor();
  await shot("outlook-needs-admin");
  await add(/^Outlook/);
  await signIn("Sign in with Microsoft", "");
  await page.getByRole("heading", { name: "Not connected" }).waitFor();
  await shot("outlook-declined");
});

await section("razorpay", async () => {
  await add(/^Razorpay Sign in/);
  await signIn("Sign in with Razorpay", /acc_PracticeMenon01/);
  await page.getByRole("heading", { name: /Razorpay is connected/ }).waitFor();
  await eventually("/integrations?tab=transactions", () => page.getByText("Website design, invoice INV-0001"));
  await shot("razorpay-transactions");
});

await section("channel", async () => {
  await add(/^Any other payment channel/);
  await dialog().getByLabel("Name", { exact: true }).fill("Instamojo");
  await dialog().getByRole("button", { name: "Add", exact: true }).click();
  await stepUpIfAsked(secret);
  await dialog().getByText("Instamojo is added").waitFor();
  await shot("channel-added");
  await dialog().getByRole("button", { name: "Done" }).click();
  const day = new Date(Date.now() - 3 * 86400000).toISOString().slice(0, 10);
  const csv = Buffer.from(`Txn When,Particulars,Rupees\n${day},Order 881 Meera,2500.00\n${day},Order 882 Kabir,1200.00\n${day},Refund order 870,-300.00\n`);
  const upload = async () => {
    await tile("Instamojo").getByRole("button", { name: "Upload statement" }).click();
    await dialog().locator("input[type=file]").setInputFiles({ name: "instamojo.csv", mimeType: "text/csv", buffer: csv });
    await dialog().getByRole("button", { name: "Upload", exact: true }).click();
  };
  await upload();
  await dialog().getByText("Which column is which?").waitFor();
  await dialog().getByLabel("Date", { exact: true }).selectOption("Txn When");
  await dialog().getByLabel("Description", { exact: true }).selectOption("Particulars");
  await dialog().getByLabel(/One amount column/).selectOption("Rupees");
  await shot("statement-columns");
  await dialog().getByRole("button", { name: "Upload", exact: true }).click();
  await dialog().getByText(/3 new transactions/).waitFor();
  await dialog().getByRole("button", { name: "Done" }).click();
  await upload(); // the same file again: columns remembered, nothing added
  await dialog().getByText(/0 new transactions.*3 already known/).waitFor();
  await dialog().getByRole("button", { name: "Done" }).click();
});

await section("record", async () => {
  await page.goto(`${BASE}/integrations?tab=transactions`);
  const row = (t) => page.getByRole("row").filter({ hasText: t }).first();
  await row("Order 881 Meera").getByRole("button", { name: "Record" }).click();
  await dialog().getByText("Something else").click();
  const accounts = dialog().getByRole("combobox").last();
  await page.waitForTimeout(500);
  const income = (await accounts.locator("option").allInnerTexts()).find((o) => /sales|service|revenue/i.test(o));
  await accounts.selectOption({ label: income });
  await shot("record-payment");
  await dialog().getByRole("button", { name: "Record", exact: true }).click();
  await toast(/Recorded in the books|Sent for approval/);
  await row("Order 882 Kabir").getByRole("button", { name: "Ignore" }).click();
  await row("Order 882 Kabir").waitFor({ state: "detached" });
  const settlement = row("Settlement to bank");
  await settlement.getByRole("button", { name: "Record" }).click();
  await page.waitForTimeout(600);
  await shot("record-settlement");
  await dialog().getByRole("button", { name: "Record", exact: true }).click();
  await dialog().waitFor({ state: "detached" });
  await page.getByText("All", { exact: true }).first().click();
  await row("Order 882 Kabir").getByText("Ignored").waitFor();
  await shot("transactions-all");
});

await section("card", async () => {
  await add(/^Any company card/);
  await shot("card-form");
  await page.keyboard.press("Escape");
});

await section("manage", async () => {
  const mail = "accounts@menonmachines.example";
  await page.goto(`${BASE}/integrations`);
  await tile(mail).getByRole("button", { name: /^More/ }).click();
  await page.getByRole("menuitem", { name: "Change label" }).click();
  await dialog().getByLabel(/Label/).fill("Accounts team");
  await dialog().getByRole("button", { name: "Save" }).click();
  await tile(mail).getByText(/Accounts team/).waitFor();
  await tile(mail).getByRole("button", { name: /^More/ }).click();
  await page.getByRole("menuitem", { name: "Disconnect" }).click();
  await page.getByRole("button", { name: "Disconnect", exact: true }).last().click();
  await stepUpIfAsked(secret);
  await tile(mail).getByText("Disconnected").waitFor();
  await shot("accounts");
  await tile(mail).getByRole("button", { name: "Sign in again" }).click();
  await stepUpIfAsked(secret);
  await page.waitForURL("**:9400/**");
  await page.getByRole("button", { name: /accounts@menonmachines/ }).click();
  await page.getByRole("heading", { name: /connected again/ }).waitFor();
});

await section("callback", async () => {
  await page.goto(`${BASE}/connect/callback?state=${"x".repeat(43)}&code=stolen`);
  await page.getByRole("heading", { name: "Not connected" }).waitFor();
  const other = await browser.newContext();
  const guest = await other.newPage();
  await guest.goto(`${BASE}/connect/callback?admin_consent=True&state=admin`);
  await guest.getByText("KoshAI is approved for your company").waitFor();
  await guest.goto(`${BASE}/connect/callback?state=${"y".repeat(43)}&code=z`);
  await guest.getByRole("link", { name: "Sign in" }).waitFor();
  await other.close();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${BASE}/integrations`);
  await tile("Instamojo").waitFor();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (wide > 0) throw new Error(`page scrolls sideways by ${wide}px on a phone`);
  const cut = await page.getByRole("group").evaluateAll((all) => all.filter((e) => e.getBoundingClientRect().right > innerWidth).length);
  if (cut) throw new Error(`${cut} account cards are cut off on a phone`);
  await shot("phone-accounts");
});

if (problems.length) { console.error("\nPROBLEMS:\n" + problems.join("\n")); process.exitCode = 1; }
else console.log("\nconnect passed");
await browser.close();
