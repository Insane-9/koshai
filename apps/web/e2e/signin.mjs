/**
 * Opening an account: the emailed code, the authenticator on a phone and on a computer, and "I'll do it later".
 *   node e2e/signin.mjs --api-log api.log [--shots <dir>]     (API started with KOSHAI_MAIL_TO_LOG=true)
 */
import { createHmac } from "node:crypto";
import { mkdirSync, readFileSync } from "node:fs";
import { chromium } from "playwright-core";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const at = process.argv.indexOf(name); return at > 0 ? process.argv[at + 1] : null; };
const SHOTS = arg("--shots");
const LOG = arg("--api-log");
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const PASSWORD = "seven purple ledgers hum at dawn";
const problems = [];
const check = (ok, what) => { console.log(`${ok ? "✓" : "✗"} ${what}`); if (!ok) problems.push(what); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function totp(secret) {
  const bits = [...secret.replace(/\s/g, "")].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from(bits.match(/.{8}/g).map((b) => parseInt(b, 2)));
  const step = Buffer.alloc(8);
  step.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const mac = createHmac("sha1", key).update(step).digest();
  return String((mac.readUInt32BE(mac[19] & 15) & 0x7fffffff) % 1e6).padStart(6, "0");
}
async function emailedCode(email) {
  for (let i = 0; i < 40; i++) {
    const line = readFileSync(LOG, "utf8").split("\n").filter((l) => l.includes(email) && l.includes("is your KoshAI code")).pop();
    const code = line?.match(/(\d{6}) is your KoshAI code/)?.[1];
    if (code) return code;
    await sleep(250);
  }
  throw new Error("no code in the log");
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const phone = { viewport: { width: 360, height: 1000 }, isMobile: true, hasTouch: true, locale: "en-IN" };
async function open(options) {
  const page = await (await browser.newContext(options)).newPage();
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  return page;
}
const shot = async (page, name) => { if (SHOTS) { await sleep(400); await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: !name.includes("phone") }); } };
async function signUp(page, email) {
  await page.goto(`${BASE}/signup`);
  await page.getByText(/any email works/).waitFor();
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("heading", { name: "Verify your email" }).waitFor();
}
async function verify(page, email) {
  const code = await emailedCode(email);
  const box = page.getByLabel("6-digit code from the email");
  await box.fill(code === "111111" ? "222222" : "111111");
  await page.getByText(/code is not right/).waitFor();
  await box.fill(code);
}

try {
  // On a phone.
  const p = await open(phone);
  const mail1 = `phone-${Date.now()}@example.com`;
  await signUp(p, mail1);
  await shot(p, "signin-phone-email");
  await verify(p, mail1);
  const link = p.getByRole("link", { name: "Open my authenticator app" });
  await link.waitFor();
  check((await link.getAttribute("href"))?.startsWith("otpauth://totp/KoshAI:"), "phone: the button opens the authenticator with KoshAI filled in");
  check(await p.getByRole("link", { name: /Google Play/ }).isVisible(), "phone: a way to get the app");
  check(!await p.getByText("Scan this code with the app").isVisible(), "phone: not told to scan its own screen");
  check(!await p.getByRole("button", { name: /do it later/ }).isVisible(), "phone: no \"later\" while the button may work");
  check(await p.evaluate(() => document.documentElement.scrollWidth <= 360), "phone: nothing scrolls sideways");
  await shot(p, "signin-phone-app");
  await p.getByRole("button", { name: /It didn.t open/ }).click();
  check(await p.getByRole("button", { name: "Copy key" }).isVisible(), "phone: a key to copy when it did not open");
  check(await p.getByRole("button", { name: /do it later/ }).isVisible(), "phone: \"later\" once it did not open");
  await shot(p, "signin-phone-not-opened");

  // On a computer: later, then a sensitive action asks for it.
  const c = await open({ viewport: { width: 1280, height: 860 }, locale: "en-IN" });
  const mail2 = `laptop-${Date.now()}@example.com`;
  await signUp(c, mail2);
  await verify(c, mail2);
  await c.getByText("Scan this code with the app").waitFor();
  check(!await c.getByRole("button", { name: /do it later/ }).isVisible(), "computer: the QR code comes first");
  await c.getByRole("button", { name: /scan right now/ }).click();
  await shot(c, "signin-laptop-later");
  await c.getByRole("button", { name: /do it later/ }).click();
  await c.waitForURL(/onboarding/);
  await c.request.get(`${BASE}/api/v1/auth/session`).then(async (r) => {
    const s = await r.json();
    check(s.email_verified && !s.second_lock_on && !s.remind_second_lock, "computer: in, with the email verified and the lock still to do");
    const made = await c.request.post(`${BASE}/api/v1/onboarding/workspace`, { data: { name: "Later Traders", state_code: "KA" }, headers: { "X-CSRF-Token": s.csrf_token, Origin: BASE } });
    check(made.status() === 201, "computer: a workspace opens");
  });

  // Signing in again goes straight in; two days later the reminder shows.
  await c.context().clearCookies();
  await c.goto(`${BASE}/login`);
  await c.getByLabel("Email", { exact: true }).fill(mail2);
  await c.getByLabel("Password").fill(PASSWORD);
  await c.getByRole("button", { name: /Continue/ }).click();
  await c.waitForURL((u) => !u.pathname.startsWith("/login"));
  await sleep(1500);
  check(!await c.getByRole("dialog", { name: "Set up your authenticator app" }).isVisible(), "no reminder on the same day");
  let due = true;
  await c.route("**/api/v1/auth/session", async (route) => {
    const reply = await route.fetch();
    await route.fulfill({ response: reply, json: { ...await reply.json(), remind_second_lock: due } });
  });
  await c.reload();
  const reminder = c.getByRole("dialog", { name: "Set up your authenticator app" });
  await reminder.waitFor();
  await reminder.getByText("Scan this code with the app").waitFor();
  await shot(c, "signin-reminder");
  await reminder.getByRole("button", { name: /scan right now/ }).click();
  due = false;
  await reminder.getByRole("button", { name: /do it later/ }).click();
  await reminder.waitFor({ state: "hidden" });
  await c.unroute("**/api/v1/auth/session");
  check(true, "the reminder can be put off");

  // Changing the password is sensitive: set the authenticator up first, then the change goes through by itself.
  await c.goto(`${BASE}/settings?tab=security`);
  await c.getByRole("button", { name: "Set up my authenticator app" }).waitFor();
  await c.getByLabel("Current password").fill(PASSWORD);
  await c.getByLabel("New password", { exact: true }).fill("nine quiet rivers count the coins");
  await c.getByLabel("Confirm new password").fill("nine quiet rivers count the coins");
  await c.getByRole("button", { name: "Change password" }).click();
  const setup = c.getByRole("dialog", { name: "Set up your authenticator app" });
  await setup.getByRole("button", { name: /scan right now/ }).click();
  const secret = (await setup.locator("code").innerText()).replace(/\s/g, "");
  await shot(c, "signin-sensitive");
  await setup.getByLabel("6-digit code from your authenticator app").fill(totp(secret));
  const codes = c.getByRole("dialog", { name: "Keep a way back in" });
  await codes.getByLabel(/stored these codes/).check();
  await codes.getByRole("button", { name: /done/ }).click();
  await c.getByText("Password changed").first().waitFor();
  check(true, "a sensitive action sets the authenticator up, then goes through");
  await c.getByText("Always on").waitFor();
  check(true, "Settings shows it is on");
  await c.context().clearCookies();
  await c.goto(`${BASE}/login`);
  await c.getByLabel("Email", { exact: true }).fill(mail2);
  await c.getByLabel("Password").fill("nine quiet rivers count the coins");
  await c.getByRole("button", { name: /Continue/ }).click();
  await c.getByRole("heading", { name: "Enter your code" }).waitFor();
  check(true, "from now on every sign-in asks for the code");

  // Left before verifying: the account is recorded, and signing in sends a code.
  const u = await open({ viewport: { width: 1280, height: 860 }, locale: "en-IN" });
  const mail3 = `half-${Date.now()}@example.com`;
  await signUp(u, mail3);
  await u.goto(`${BASE}/login`);
  await u.getByLabel("Email", { exact: true }).fill(mail3);
  await u.getByLabel("Password").fill(PASSWORD);
  await u.getByRole("button", { name: /Continue/ }).click();
  await u.getByText(/recorded but not verified/).waitFor();
  await shot(u, "signin-unverified");
  check(true, "an unverified email is told so at sign-in");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n").slice(0, 3).join(" ")}`);
} finally {
  await browser.close();
}
if (problems.length) { console.error(`\nFAILED:\n${problems.map((p) => `  ✗ ${p}`).join("\n")}`); process.exit(1); }
console.log("\nsign-in passed");
