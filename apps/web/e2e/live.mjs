/**
 * One short journey against the real Sarvam API: node e2e/live.mjs --clip <speech.wav> [--shots <dir>]
 * It SPENDS CREDITS (well under one rupee), so it is not part of the normal suites. Start the API with a key in .env.
 */
import { chromium } from "playwright-core";
import { openMira } from "./open-mira.mjs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const arg = (name) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : null; };
const SHOTS = arg("--shots");
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", `--use-file-for-fake-audio-capture=${arg("--clip")}%noloop`, "--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
const page = await context.newPage();
page.setDefaultTimeout(30000);
const problems = [];
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
page.on("response", async (r) => {
  if (!/assistant\/(turn|speak|layout)/.test(r.url())) return;
  const body = await r.json().catch(() => ({}));
  console.log(`  ${r.status()} ${r.url().split("/assistant")[1]}`, JSON.stringify({ transcript: body.transcript, reply: body.reply, commands: body.commands, audio: body.audio_base64?.length, code: body.error?.code }));
});
const shot = async (name) => { await page.waitForTimeout(600); if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
try {
  await signUp(page, BASE, "live");
  await page.getByText(/^Sarvam ₹/).waitFor();
  await openMira(page);
  const spoken = page.waitForResponse((r) => r.url().endsWith("/assistant/turn/voice"));
  const audio = page.waitForResponse((r) => r.url().endsWith("/assistant/speak"), { timeout: 45000 });
  await page.getByRole("dialog").getByRole("button", { name: /talk|speak|mic|record/i }).first().click();
  if ((await spoken).status() !== 200) problems.push("the voice turn failed");
  if (!(await (await audio).json()).audio_base64) problems.push("no spoken reply");
  await shot("1-voice");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /^Customise/ }).click();
  await page.getByLabel("What should change?").fill("I only care about whether I will run out of money, declutter the rest");
  const layout = page.waitForResponse((r) => r.url().endsWith("/assistant/layout"));
  await page.keyboard.press("Enter");
  await layout;
  await page.waitForTimeout(500);
  if (!(await page.getByText("Unsaved preview").count())) problems.push("Sarvam's suggestion made no preview");
  await shot("2-layout");
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await page.reload();
  await page.getByRole("button", { name: /^Sarvam credits/ }).click();
  await page.getByText(/left of/).waitFor();
  await shot("3-credits");
  console.log(await page.getByText(/left of/).locator("..").innerText());
} catch (err) { problems.push(err.message.split("\n").slice(0, 4).join(" ")); await shot("failure"); }
await browser.close();
console.log(problems.length ? `FAILED\n${problems.join("\n")}` : "live journey passed");
process.exit(problems.length ? 1 : 0);
