/**
 * A person's own assistant in Sarvam Cowork, end to end in a real browser, against a running stack:
 *
 *   node e2e/cowork.mjs --api-log <path to the API's stdout log> [--shots <dir>]
 *
 * An owner connects, invites an accountant and lets teammates connect. The accountant connects too, submits an entry and
 * presses “Remind”. This file plays Cowork's part: it calls the connector with each person's key.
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
const problems = [];
const check = (ok, what) => { console.log(`  ${ok ? "✓" : "✗"} ${what}`); if (!ok) problems.push(what); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const mateEmail = `clerk-${Date.now()}@example.com`;

async function person(who, viewport) {
  const ctx = await browser.newContext({ viewport, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["clipboard-read", "clipboard-write"] });
  const p = await ctx.newPage();
  p.setDefaultTimeout(15_000);
  // Chrome sometimes moves a request to https, which localhost does not have.
  p.on("console", (m) => { if (m.type() === "error" && !(BASE.startsWith("http://localhost") && m.text().includes("ERR_SSL_PROTOCOL_ERROR")) && !/Failed to load resource.*(401|403|404|409|410|422)/.test(m.text())) problems.push(`${who} console: ${m.text()}`); });
  p.on("pageerror", (e) => problems.push(`${who} pageerror: ${e.message}`));
  return p;
}
async function signUp(p, name, email) {
  await p.getByLabel("Your name").fill(name);
  await p.getByLabel("Email", { exact: true }).fill(email);
  await p.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await p.getByRole("button", { name: /Continue/ }).click();
  await p.getByRole("button", { name: /scan right now/ }).click();
  await p.waitForLoadState("networkidle");
  await p.getByLabel(/6-digit code/).fill(totp((await p.locator("code").first().innerText()).replace(/\s/g, "")));
  await p.getByLabel(/stored these codes/).check();
}
async function rpc(key, method, params) {
  const r = await fetch(`${BASE}/api/v1/mcp`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }) });
  return { status: r.status, ...(await r.json()) };
}
const call = async (key, name, args = {}) => (await rpc(key, "tools/call", { name, arguments: args })).result.structuredContent;
async function connect(p, name) {
  await p.goto(`${BASE}/settings?tab=assistant`);
  await p.getByRole("button", { name: "Connect my assistant" }).click();
  await p.getByText("Finish in Cowork").waitFor();
  const [address, key] = await p.locator("main code").allInnerTexts();
  check(address === `${BASE}/api/v1/mcp` && key.startsWith("ksk_"), `${name} gets an address and a key`);
  return key;
}
const shot = (p, name) => (SHOTS ? p.waitForTimeout(400).then(() => p.screenshot({ path: `${SHOTS}/cowork-${name}.png`, fullPage: true })) : null);

const owner = await person("owner", { width: 1440, height: 900 });
try {
  console.log("an owner, alone, connects");
  await owner.goto(`${BASE}/signup`);
  await signUp(owner, "Asha Verma", `cowork-${Date.now()}@example.com`);
  await owner.getByRole("button", { name: /Set up my workspace/ }).click();
  await owner.waitForURL("**/onboarding");
  await owner.getByLabel("What is the business called?").fill("Verma Labs");
  await owner.getByRole("button", { name: /Open my books/ }).click();
  await owner.waitForURL("**/home**");
  const ownerKey = await connect(owner, "the owner");
  await shot(owner, "01-owner");
  check((await call(ownerKey, "who_am_i")).mode === "solo", "the assistant knows it works for one person");
  await owner.getByRole("button", { name: "I have saved the key" }).click();
  await owner.reload();
  await owner.getByText(/Last used/).waitFor();
  check(!(await owner.content()).includes(ownerKey), "the key is never shown again");

  console.log("a teammate joins, and connects once the owner agrees");
  await owner.goto(`${BASE}/org`);
  await owner.getByRole("tab", { name: "People" }).click();
  await owner.getByRole("button", { name: "Invite", exact: true }).first().click();
  await owner.getByRole("dialog").getByLabel("Email").fill(mateEmail);
  await owner.getByRole("dialog").getByLabel("Role").selectOption("accountant");
  await owner.getByRole("dialog").getByRole("button", { name: "Send invitation" }).click();
  await owner.getByRole("cell", { name: mateEmail }).waitFor();
  const link = /(http\S+\/invite\/accept\?token=[A-Za-z0-9_-]+)/.exec(readFileSync(API_LOG, "utf8").split("\n").filter((l) => l.includes(mateEmail)).join("\n"))[1].replace(/^https?:\/\/[^/]+/, BASE);
  const mate = await person("teammate", { width: 390, height: 844 });
  await mate.goto(link);
  await mate.getByRole("button", { name: "Create an account" }).click();
  await mate.waitForURL("**/signup");
  await signUp(mate, "Ravi Iyer", mateEmail);
  await mate.getByRole("button", { name: /Continue to the invitation/ }).click();
  await mate.waitForURL("**/invite/accept");
  await mate.getByRole("button", { name: "Accept and join" }).click();
  await mate.waitForURL("**/home**");
  await mate.goto(`${BASE}/settings?tab=assistant`);
  await mate.getByText(/Ask your workspace owner/).waitFor();
  check((await mate.getByRole("button", { name: "Connect my assistant" }).count()) === 0, "not before the owner agrees");
  await owner.goto(`${BASE}/settings?tab=assistant`);
  await owner.getByLabel(/Let teammates connect/).click();
  await owner.getByText("Teammates can connect now").waitFor();
  const mateKey = await connect(mate, "the teammate");
  check(await mate.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "it fits a phone");
  await shot(mate, "02-teammate-phone");

  console.log("someone is holding things up");
  const posted = await mate.evaluate(async () => {
    const s = await (await fetch("/api/v1/auth/session")).json();
    const today = new Date(Date.now() + 5.5 * 3600e3).toISOString().slice(0, 10);
    const line = (account, debit, credit) => ({ account, debit_minor: debit, credit_minor: credit });
    const r = await fetch("/api/v1/ledger/journals", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": s.csrf_token }, body: JSON.stringify({ entry_date: today, narration: "Office rent", lines: [line("rent_expense", 900000, 0), line("bank_primary", 0, 900000)] }) });
    return `${r.status} ${await r.text()}`;
  });
  check(posted.startsWith("20"), `the entry waits for approval${posted.startsWith("20") ? "" : `: ${posted}`}`);
  const waiting = (await call(mateKey, "list_pending_approvals")).items[0];
  check(waiting.waiting_on[0].untrusted_text === "Asha Verma" && !waiting.awaiting_you, "the teammate's assistant says who is holding it");
  check((await call(ownerKey, "list_pending_approvals")).items[0].awaiting_you, "the owner's assistant says it waits on them");
  await mate.goto(waiting.open_in_koshai);
  await mate.getByRole("button", { name: "Remind", exact: true }).click();
  await mate.getByText("Reminded Asha Verma").waitFor();
  await shot(mate, "03-remind-phone");
  check((await call(mateKey, "remind_approver", { request_id: waiting.id })).error.code === "already_reminded", "the assistant cannot remind again the same day");
  await owner.goto(`${BASE}/home`);
  await owner.getByRole("button", { name: /notifications/i }).first().click();
  await owner.getByText("Ravi Iyer is waiting for your approval").waitFor();
  check(true, "the owner is told");

  console.log("off means off");
  await owner.goto(`${BASE}/settings?tab=assistant`);
  await owner.getByLabel(/Let teammates connect/).click();
  await owner.getByText("Teammates are disconnected").waitFor();
  check((await rpc(mateKey, "ping")).status === 401 && (await rpc(ownerKey, "ping")).status === 200, "teammates lose access at once, the owner keeps theirs");
  await owner.getByRole("button", { name: "Disconnect", exact: true }).click();
  await owner.getByRole("dialog").getByRole("button", { name: "Disconnect" }).click();
  await owner.getByRole("button", { name: "Connect my assistant" }).waitFor();
  check((await rpc(ownerKey, "ping")).status === 401, "and the owner can disconnect too");
} catch (error) {
  problems.push(String(error));
  if (SHOTS) for (const ctx of browser.contexts()) for (const p of ctx.pages()) await p.screenshot({ path: `${SHOTS}/cowork-fail-${Math.random().toString(36).slice(2, 6)}.png` }).catch(() => undefined);
}
await browser.close();
if (problems.length) { console.error(`\n${problems.length} problem(s):\n- ${problems.join("\n- ")}`); process.exit(1); }
console.log("\nAssistants work end to end.");
