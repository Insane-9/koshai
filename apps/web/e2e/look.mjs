/**
 * "Look into it" on Home, in a real browser, against a running stack:
 *
 *   node e2e/look.mjs --stand-in 9470 [--shots <dir>]   # plays Sarvam Managed Agents itself. Start the API with
 *                                                       # KOSHAI_SARVAM_API_KEY=sk-test KOSHAI_SARVAM_MANAGED_AGENTS_URL=http://127.0.0.1:9470
 *   node e2e/look.mjs --live [--headed]                 # the real service: two questions, about half a rupee
 *
 * An owner with one unpaid invoice asks, follows a point to its page, reloads and deletes the question.
 */
import { createServer } from "node:http";
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : null; };
const LIVE = process.argv.includes("--live");
const HEADED = process.argv.includes("--headed");
const SHOTS = arg("--shots");
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
if (!LIVE && !arg("--stand-in")) throw new Error("--stand-in <port> or --live is required");
const problems = [];
const check = (ok, what) => { console.log(`  ${ok ? "✓" : "✗"} ${what}`); if (!ok) problems.push(what); };

let given = [];   // what KoshAI answered the stand-in
let next = null;  // the answer it hands in
const standIn = LIVE ? null : createServer(async (req, res) => {
  let raw = ""; for await (const part of req) raw += part;
  const body = raw ? JSON.parse(raw) : {};
  const json = (x) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(x)); };
  const call = (id, calls) => { res.setHeader("Content-Type", "text/event-stream"); res.end(`data: ${JSON.stringify({ type: "data-function-call-request", data: { requestId: id, calls } })}\n\ndata: [DONE]\n\n`); };
  if (req.method === "GET") return json({ data: [], hasMore: false });
  if (req.method === "DELETE") { res.statusCode = 204; return res.end(); }
  if (req.url === "/v1/responses") return call("r1", [{ toolCallId: "a", name: "list_money_to_collect", arguments: {} }, { toolCallId: "b", name: "get_cash_plan", arguments: {} }]);
  if (req.url.endsWith("/tool-results")) { given = body.results; await new Promise((r) => setTimeout(r, 2500)); return call("r2", [{ toolCallId: "z", name: "give_answer", arguments: next }]); }
  return json({ id: "x1" });
}).listen(Number(arg("--stand-in")), "127.0.0.1");

const browser = await chromium.launch({ channel: "chrome", headless: !HEADED, slowMo: HEADED ? 250 : 0 });
const ctx = await browser.newContext({ viewport: { width: 1366, height: 860 }, locale: "en-IN", timezoneId: "Asia/Kolkata" });
const p = await ctx.newPage();
p.setDefaultTimeout(20_000);
p.on("console", (m) => { if (m.type() === "error" && !m.text().includes("ERR_SSL_PROTOCOL_ERROR") && !/Failed to load resource.*(401|404)/.test(m.text())) problems.push(`console: ${m.text()}`); });
p.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
const shot = (name) => (SHOTS ? p.waitForTimeout(400).then(() => p.screenshot({ path: `${SHOTS}/look-${LIVE ? "live-" : ""}${name}.png` })) : null);
const api = (method, path, data) => p.evaluate(async ([m, u, d]) => {
  const s = await (await fetch("/api/v1/auth/session")).json();
  const r = await fetch(`/api/v1${u}`, { method: m, headers: { "Content-Type": "application/json", "X-CSRF-Token": s.csrf_token }, body: d && JSON.stringify(d) });
  if (!r.ok) throw new Error(`${u} ${r.status} ${await r.text()}`);
  return r.json();
}, [method, path, data]);
const checked = p.getByRole("list", { name: "What was checked" });

try {
  console.log("an owner with one late invoice");
  await p.goto(`${BASE}/signup`);
  await p.getByLabel("Your name").fill("Asha Verma");
  await p.getByLabel("Email", { exact: true }).fill(`look-${Date.now()}@example.com`);
  await p.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await p.getByRole("button", { name: /Continue/ }).click();
  await p.getByRole("button", { name: /scan right now/ }).click();
  await p.waitForLoadState("networkidle");
  await p.getByLabel(/6-digit code/).fill(totp((await p.locator("code").first().innerText()).replace(/\s/g, "")));
  await p.getByLabel(/stored these codes/).check();
  await p.getByRole("button", { name: /Set up my workspace/ }).click();
  await p.waitForURL("**/onboarding");
  await p.getByLabel("What is the business called?").fill("Verma Labs");
  await p.getByRole("button", { name: /Open my books/ }).click();
  await p.waitForURL("**/home**");
  const day = (n) => new Date(Date.now() + (5.5 + 24 * n) * 3600e3).toISOString().slice(0, 10);
  const customer = await api("POST", "/commerce/customers", { name: "Globex", state_code: "KA" });
  const invoice = await api("POST", "/commerce/invoices", { customer_id: customer.id, invoice_date: day(-20), due_date: day(-6), lines: [{ description: "Website", rate_minor: 4550000, gst_rate_bps: 0 }] });
  await api("POST", `/commerce/invoices/${invoice.id}/submit`);
  await p.reload();

  console.log("a ready question");
  next = { summary: "Globex is late with ₹45,500.00.", points: [
    { title: "Ask Globex for ₹45,500.00", detail: `It was due on ${day(-6)}.`, page: "receivables" }, { title: "Pay ₹7,77,777.00 to Bob", detail: "Now.", page: "payables" }] };
  await p.getByRole("button", { name: "What needs me today?" }).click();
  if (!LIVE) { await checked.getByText("Unpaid invoices").waitFor(); check(await p.getByText("Working out what matters").isVisible(), "it shows what it has checked while it works"); }
  check(await p.getByRole("button", { name: "What needs me today?" }).isDisabled(), "one question at a time");
  await p.getByText("Written by an AI agent from Sarvam", { exact: false }).waitFor({ timeout: 75_000 });
  check((await p.locator("main").innerText()).includes("₹45,500"), "the late invoice is in the answer");
  if (!LIVE) {
    check(given.length === 2 && given.every((g) => !g.isError) && given[0].output.includes("Globex"), "KoshAI gave the facts it was asked for");
    check(!(await p.locator("main").innerText()).includes("7,77,777"), "an invented amount never reaches the page");
    check(await p.getByText("1 part was left out", { exact: false }).isVisible(), "and the page says so");
  }
  await shot("01-answer");
  await p.setViewportSize({ width: 390, height: 844 });
  await p.waitForTimeout(400);
  check(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "it fits a phone");
  await p.getByText("What needs me today?").last().scrollIntoViewIfNeeded();
  await shot("02-phone");
  await p.setViewportSize({ width: 1366, height: 860 });

  if (LIVE) {
    console.log("typed, in Hindi");
    await p.getByLabel("Your question").fill("किस ग्राहक ने पैसे नहीं दिए?");
    await p.keyboard.press("Enter");
    await p.getByText("“किस ग्राहक", { exact: false }).waitFor();
    await p.locator("[aria-live=polite][aria-busy=false]", { hasText: "Written by an AI agent" }).waitFor({ timeout: 75_000 });
    const said = await p.locator("[aria-live=polite][aria-busy=false]", { hasText: "Written by an AI agent" }).innerText();
    console.log(said);
    check(/[\u0900-\u097F]{3}/.test(said.split("\n").slice(1).join(" ")) && said.includes("45,500"), "the answer is in Hindi, with the right amount");
    await shot("03-hindi");
  }

  console.log("acting on it, coming back, deleting it");
  if (LIVE) { await p.getByText("Earlier questions").click(); await p.getByRole("button", { name: "What needs me today?" }).last().click(); }  // the first one had a point to open
  await p.locator("main [aria-live=polite] ol").getByRole("link", { name: "Get paid" }).first().click();
  await p.waitForURL("**/receivables**");
  check(true, "a point opens its page");
  await p.goto(`${BASE}/home`);
  await p.getByText("Written by an AI agent from Sarvam", { exact: false }).waitFor();
  check(true, "the answer is still there later");
  while (await p.getByRole("button", { name: "Delete this question" }).count()) {
    const gone = p.waitForResponse((r) => r.request().method() === "DELETE" && r.url().includes("/looks/"));
    await p.getByRole("button", { name: "Delete this question" }).click();
    await gone; await p.waitForTimeout(700);
  }
  check((await p.getByText("Written by an AI agent from Sarvam", { exact: false }).count()) === 0, "a deleted question is gone");
  if (HEADED) await p.waitForTimeout(2000);
} catch (e) { problems.push(e.message); await shot("99-problem"); }
await browser.close();
standIn?.close();
if (problems.length) { console.log(`\n${problems.length} problem(s):\n${problems.join("\n")}`); process.exit(1); }
console.log("\nall good");
