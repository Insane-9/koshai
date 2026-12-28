/** The front page and "Hey Mira" on a phone: node e2e/landing.mjs [--shots <dir>]. No Sarvam key or credits needed. */
import { chromium } from "playwright-core";
import { mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const check = (ok, why) => { if (!ok) problems.push(why); else console.log(`  ✓ ${why}`); };
const shot = async (page, name, full = false) => { if (SHOTS) await page.screenshot({ path: join(SHOTS, `${name}.png`), fullPage: full }); };

// A real microphone file, not a script inside the page: 3 s of quiet, then 1.2 s of a soft voice-like sound, repeated.
const rate = 16000, quiet = 3 * rate, sound = 1.2 * rate, wav = Buffer.alloc(44 + (quiet + sound) * 2);
wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(wav.length - 44, 40);
for (let n = 0; n < sound; n += 1) wav.writeInt16LE(Math.round(2600 * Math.sin((2 * Math.PI * 220 * n) / rate) * (0.6 + 0.4 * Math.sin((2 * Math.PI * 5 * n) / rate))), 44 + (quiet + n) * 2);
const mic = join(tmpdir(), `koshai-mic-${process.pid}.wav`);
writeFileSync(mic, wav);

// No autoplay switch here: phones hold sound back until the first touch, and so does this browser.
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${mic}`] });
const watch = (page) => {
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(m.text())) problems.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
};

try {
  for (const [name, width, height, scheme] of [["wide", 1440, 900, "light"], ["wide-dark", 1440, 900, "dark"], ["tablet", 820, 1100, "light"], ["phone", 390, 844, "light"], ["phone-dark", 390, 844, "dark"], ["small", 320, 640, "light"]]) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, locale: "en-IN" });
    const page = await ctx.newPage();
    watch(page);
    await page.goto(BASE);
    await page.waitForLoadState("networkidle");
    check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${name}: nothing sticks out sideways`);
    await shot(page, `${name}-top`);
    check(await page.locator("header").getByRole("link", { name: "Guide", exact: true }).isVisible(), `${name}: the guide is one tap away on the front page`);
    await page.getByRole("button", { name: "Ask them when they will pay" }).click();
    await page.getByText("Covered").waitFor({ timeout: 5000 });
    const demo = page.locator("section", { has: page.getByRole("heading", { name: "A dashboard that does what you say" }) });
    const order = () => demo.locator("[data-widget]").evaluateAll((els) => els.map((e) => e.dataset.widget));
    await page.getByRole("button", { name: "Put tax first" }).click();
    await page.getByLabel("Tell the dashboard what to change").fill("show the chart as lines and hide spending");
    await page.keyboard.press("Enter");
    await page.waitForTimeout(500);
    const now = await order();
    check(now[0] === "tax" && !now.includes("spend"), `${name}: the dashboard does what it is told (${now})`);
    await shot(page, `${name}-full`, true);
    await ctx.close();
  }

  console.log("the guide before signing in");
  for (const path of ["/login", "/signup"]) for (const width of [320, 390, 1440]) {
    const ctx = await browser.newContext({ viewport: { width, height: 844 }, locale: "en-IN" });
    const page = await ctx.newPage();
    watch(page);
    await page.goto(`${BASE}${path}`);
    await page.waitForLoadState("networkidle");
    check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${path} at ${width}: nothing sticks out sideways`);
    await shot(page, `auth${path.slice(1)}-${width}`);
    await page.getByRole("link", { name: "Guide", exact: true }).click();
    await page.getByRole("heading", { name: "How to use KoshAI" }).waitFor();
    await ctx.close();
  }

  console.log("hey mira on a phone");
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
  await ctx.addInitScript(() => {
    window.localStorage.setItem("koshai.welcome-hidden", "1"); // it says the same notice itself; e2e/welcome.mjs
    window.__asked = 0;
    const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (c) => { window.__asked += 1; return real(c); };
  });
  let words = "some talk about lunch";
  let clips = 0;
  await ctx.route("**/api/**/auth/session", async (route) => {
    const r = await route.fetch();
    const body = await r.json().catch(() => null);
    await route.fulfill(body?.ai_provider ? { response: r, json: { ...body, ai_provider: "sarvam" } } : { response: r });
  });
  await ctx.route("**/assistant/transcribe", (route) => { clips += 1; return route.fulfill({ json: { text: words } }); });
  const page = await ctx.newPage();
  watch(page);
  await signUp(page, BASE, "phone");
  await page.goto(`${BASE}/home`); // opened afresh, nothing touched yet
  await page.waitForFunction(() => window.__asked === 1, null, { timeout: 8000 });
  check(true, "the microphone is asked for as soon as the app opens");
  await page.getByText(/short clips of talk near this device go to Sarvam/).waitFor(); // her panel opens itself once to say so
  await shot(page, "mira-asks");
  const until = async (done, ms) => { for (let t = 0; t < ms && !done(); t += 200) await page.waitForTimeout(200); return done(); };
  check(await until(() => clips >= 2, 20000), `a soft voice is heard without touching the screen (${clips} clips)`);
  check(await page.evaluate(() => window.__asked) === 1, "the microphone stays open between clips");
  check(await page.getByLabel("Message Mira").count() === 0, "ordinary talk does not open Mira");
  words = "Hey Mira";
  await page.getByText("Listening…").waitFor({ timeout: 15000 });
  check(true, "“Hey Mira” opens her and she listens");
  await shot(page, "mira-listens");

  console.log("microphone refused, then allowed");
  await ctx.clearPermissions();
  await page.goto(`${BASE}/home`);
  await page.waitForTimeout(1500);
  const before = clips;
  words = "nothing";
  await ctx.grantPermissions(["microphone"], { origin: BASE });
  check(await until(() => clips > before, 15000), "allowing it later in the browser's settings is enough");
  await ctx.close();
} catch (error) {
  problems.push(`flow: ${error.message.split("\n")[0]}`);
} finally {
  await browser.close();
}
if (problems.length) { console.log(`\n${problems.length} problem(s):`); for (const p of problems) console.log(`  ✗ ${p}`); process.exit(1); }
console.log("\nAll good.");
