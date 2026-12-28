/** Mira hears her name again after she was closed, in a noisy room, and after her page was left: node e2e/wake.mjs */
import { chromium } from "playwright-core";
import { fakeVoice } from "./fake-voice.mjs";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const problems = [];
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: "en-IN" });
const voice = await fakeVoice(context, BASE, { wake: true });
// A steady noise under everything, like a fan: sessionStorage "hum" says how loud.
await context.addInitScript(() => {
  const open = navigator.mediaDevices.getUserMedia;
  navigator.mediaDevices.getUserMedia = async () => {
    const stream = await open();
    const loud = Number(sessionStorage.getItem("hum") ?? 0);
    if (!loud) return stream;
    const audio = new AudioContext();
    const mixed = audio.createMediaStreamDestination();
    const fan = audio.createOscillator();
    const volume = audio.createGain();
    fan.frequency.value = 180;
    volume.gain.value = loud;
    audio.createMediaStreamSource(stream).connect(mixed);
    fan.connect(volume).connect(mixed);
    fan.start();
    return mixed.stream;
  };
});
const page = await context.newPage();
page.setDefaultTimeout(12_000);
page.on("pageerror", (e) => problems.push(e.message));
const { listening, hear } = voice.on(page);
const flash = page.getByTestId("wake-flash");
const close = async () => { await page.keyboard.press("Escape"); await page.getByLabel("Message Mira").waitFor({ state: "detached" }); };
async function wakes(when) {
  await page.waitForTimeout(700);
  await hear("hey mira");
  const heard = await flash.waitFor({ timeout: 6000 }).then(() => flash.waitFor({ state: "detached" })).then(() => true, () => false);
  console.log(`  ${heard ? "✓" : "✗"} ${when}`);
  if (!heard) problems.push(`deaf: ${when}`);
}
try {
  await signUp(page, BASE, "wake");
  await page.goto(`${BASE}/home`);
  await listening();
  await wakes("the first time");
  await close();
  await wakes("closed at once");
  await page.waitForTimeout(2500);
  await close();
  await wakes("closed while she listened");
  await close();
  await page.goto(`${BASE}/copilot`);
  await listening();
  await wakes("on her own page");
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await page.waitForURL("**/home");
  await wakes("her page was left while she listened");
  for (const loud of [0.08, 0.15]) {
    await page.evaluate((v) => sessionStorage.setItem("hum", String(v)), loud);
    await page.goto(`${BASE}/home`);
    await page.waitForTimeout(5000);
    const before = voice.clips;
    await page.waitForTimeout(3000);
    if (voice.clips !== before) problems.push(`the noise alone (${loud}) was sent to be written down`);
    await wakes(`in steady noise (${loud})`);
    await close();
    await wakes(`in steady noise (${loud}), closed`);
  }
  await page.evaluate(() => sessionStorage.removeItem("hum"));
  await context.clearCookies();
  await page.goto(`${BASE}/try`);
  await page.getByRole("button", { name: "Continue without an account" }).click();
  await page.waitForURL("**/home");
  await listening();
  await wakes("in the sample business, without an account");
  await close();
  await wakes("in the sample business, closed");
} catch (e) { problems.push(e.message); }
await browser.close();
console.log(problems.length ? `FAILED\n${problems.join("\n")}` : "wake passed");
process.exit(problems.length ? 1 : 0);
