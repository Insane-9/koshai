/**
 * Reporting a problem, and the admin page that belongs to whoever runs the server. No Sarvam needed:
 *
 *   node e2e/support.mjs [--shots <dir>]
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { fakeVoice } from "./fake-voice.mjs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const i = process.argv.indexOf("--shots");
const SHOTS = i > 0 ? process.argv[i + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-ui-for-media-stream"] });
const context = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
await fakeVoice(context, BASE);
const page = await context.newPage();
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
const shot = async (name) => { await page.waitForTimeout(400); if (SHOTS) await page.screenshot({ path: `${SHOTS}/support-${name}.png` }); console.log(`  ✓ ${name}`); };
const dialog = page.getByRole("dialog", { name: "Report a problem" });
const sent = async (note) => {
  if (note) await dialog.getByLabel(/What went wrong/).fill(note);
  await dialog.getByRole("button", { name: "Send report" }).click();
  await page.getByText("Report sent. Thank you!").last().waitFor();
  await dialog.waitFor({ state: "detached" });
};

try {
  console.log("someone who cannot sign in can report it");
  await page.goto(`${BASE}/login`);
  await page.getByLabel(/email/i).fill("nobody@example.com");
  await page.getByLabel("Password").fill("not the right password");
  await page.getByRole("button", { name: /Continue|Sign in/ }).first().click();
  await page.getByRole("button", { name: "Report", exact: true }).first().click();
  await shot("signed-out");
  await sent("I am sure this is my password");

  console.log("sign up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(`support-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle");
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("a reply from Mira can be reported from inside her window");
  await page.getByRole("button", { name: "Ask Mira" }).click();
  await page.getByLabel("Message Mira").fill("paid 700 for lunch");
  await page.getByLabel("Message Mira").press("Enter");
  await page.getByRole("button", { name: "Report this reply" }).first().click();
  await dialog.getByText("paid 700 for lunch").waitFor();
  await shot("mira-reply");
  await sent("It should have asked who I paid");
  if (!await page.getByLabel("Message Mira").count()) problems.push("sending a report closed Mira");

  console.log("saying it opens the form, for this reply or the whole chat");
  await page.getByLabel("Message Mira").fill("Report this issue");
  await page.getByLabel("Message Mira").press("Enter");
  await dialog.getByText(/Which account was this paid from/).waitFor(); // the reply before, not "I've opened the form"
  await dialog.getByRole("radio", { name: "The whole chat" }).click();
  await dialog.getByText(/Me: paid 700 for lunch/).waitFor();
  await shot("whole-chat");
  await sent("Three things went wrong in this chat");
  await page.keyboard.press("Escape");

  console.log("a problem without a message, from the account menu");
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitem", { name: "Report a problem" }).click();
  if (!await dialog.getByRole("button", { name: "Send report" }).isDisabled()) problems.push("an empty report could be sent");
  await sent("The totals look wrong on my phone");

  console.log("the admin page lists them, and switches Sarvam off for everyone");
  await page.goto(`${BASE}/settings?tab=admin`);
  await page.getByText("It should have asked who I paid").waitFor();
  await page.getByText("I am sure this is my password").waitFor();
  await page.getByText("Not signed in").first().waitFor();
  await shot("reports");
  await page.getByRole("listitem").filter({ hasText: "The totals look wrong on my phone" }).getByRole("button", { name: "Mark fixed" }).click();
  await page.getByText("The totals look wrong on my phone").waitFor({ state: "detached" });
  await page.getByRole("switch", { name: "Sarvam calls" }).click();
  await page.getByRole("button", { name: "Switch off" }).click();
  const toastReport = page.locator("[data-sonner-toast]").filter({ hasText: "Sarvam is off for everyone" });
  await toastReport.getByRole("button", { name: "Report" }).waitFor(); // every short message can be reported
  await shot("switched-off");
  await page.getByRole("button", { name: "Ask Mira" }).click();
  await page.getByRole("status").filter({ hasText: "Please contact the admin." }).waitFor();
  await page.getByRole("button", { name: "Speak", exact: true }).click();
  await page.locator("[data-sonner-toast]").filter({ hasText: "switched off in the admin settings" }).waitFor();
  await shot("told-to-ask-the-admin");
  await page.keyboard.press("Escape");
  await page.getByRole("switch", { name: "Sarvam calls" }).click();
  await page.getByText("Sarvam is on again").waitFor();

  console.log("on a phone");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await page.getByText("It should have asked who I paid").waitFor();
  if (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)) problems.push("the admin page is wider than a phone");
  await shot("phone");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n").slice(0, 3).join(" ")}`);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/support-failure.png` }).catch(() => undefined);
} finally {
  await browser.close();
}
if (problems.length) {
  console.error("\nFAILED:\n" + problems.map((p) => `  - ${p}`).join("\n"));
  process.exit(1);
}
console.log("\nsupport e2e passed");
