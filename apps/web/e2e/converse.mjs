/** Talking with Mira like with a person: node e2e/converse.mjs [--shots <dir>]. Spends nothing. */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { fakeVoice } from "./fake-voice.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
const check = (ok, why) => { if (!ok) problems.push(why); console.log(`  ${ok ? "✓" : "✗"} ${why}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--autoplay-policy=no-user-gesture-required"] });
/** Six seconds of quiet sound: long enough to be cut off. */
const longWav = (() => { const n = 16000 * 6, b = Buffer.alloc(44 + n * 2); b.write("RIFF", 0); b.writeUInt32LE(36 + n * 2, 4); b.write("WAVEfmt ", 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(16000, 24); b.writeUInt32LE(32000, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write("data", 36); b.writeUInt32LE(n * 2, 40); for (let i = 0; i < n; i += 1) b.writeInt16LE(Math.round(Math.sin(i / 6) * 3000), 44 + i * 2); return b.toString("base64"); })();

async function person(options, wake = true) {
  const context = await browser.newContext({ locale: "en-IN", timezoneId: "Asia/Kolkata", ...options });
  const voice = await fakeVoice(context, BASE, { wake });
  await context.addInitScript(() => {
    window.localStorage.setItem("koshai.welcome-hidden", "1");
    window.__sounds = [];
    const play = HTMLMediaElement.prototype.play, pause = HTMLMediaElement.prototype.pause;
    HTMLMediaElement.prototype.play = function () { window.__sounds.push({ at: performance.now(), what: "play" }); return play.call(this); };
    HTMLMediaElement.prototype.pause = function () { if (!this.paused) window.__sounds.push({ at: performance.now(), what: "cut", after: this.currentTime }); return pause.call(this); };
  });
  let said = "";
  await context.route("**/assistant/speak", async (route) => { const body = await (await route.fetch()).json(); said = body.text ?? ""; await route.fulfill({ json: { language: "en-IN", ...body, audio_base64: longWav, mime: "audio/wav" } }); });
  const page = await context.newPage();
  page.setDefaultTimeout(12_000);
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.goto(`${BASE}/try`);
  await page.getByRole("button", { name: "Continue without an account" }).click();
  await page.waitForURL("**/home");
  return { page, voice, ...voice.on(page), said: () => said, shot: async (n) => { if (SHOTS) await page.screenshot({ path: join(SHOTS, `converse-${n}.png`) }); } };
}
const mood = (page, is) => page.locator(`[data-mood="${is}"]`).waitFor({ timeout: 9000 });
const mine = (page) => page.getByRole("log").locator("li", { has: page.getByLabel("Spoken") });

try {
  console.log("a conversation");
  const a = await person({ viewport: { width: 1280, height: 860 } });
  const { page, hear } = a;
  await a.listening();
  await mood(page, "waiting");
  await a.shot("1-waiting");
  await hear("hey mira");
  await mood(page, "listening");
  await page.getByText("Listening…").waitFor();
  await page.waitForTimeout(1600); await a.shot("2-listening");
  await hear("what is my cash balance");
  await mood(page, "speaking");
  check(await page.evaluate(() => window.__micOpen()), "the microphone stays open while she speaks");
  await page.waitForTimeout(900); await a.shot("3-speaking");
  const began = await page.evaluate(() => performance.now());
  await hear("who is late to pay me");
  await page.waitForFunction(() => window.__sounds.some((s) => s.what === "cut"));
  const cut = await page.evaluate((t) => window.__sounds.find((s) => s.what === "cut").at - t, began);
  check(cut < 900, `she stops when they speak (${Math.round(cut - 200)} ms after the first sound)`);
  await mine(page).nth(1).waitFor();
  check(/who is late/.test(await mine(page).nth(1).innerText()), "and answers what they said over her, with no button pressed");
  await mood(page, "speaking");
  await page.waitForTimeout(900);
  const before = await mine(page).count();
  await hear(a.said().split(/[.!?₹]/)[0].trim() || a.said()); // her own voice from the speaker
  await page.waitForTimeout(2800);
  check(await mine(page).count() === before, "her own voice in the microphone is not answered");
  await hear("");
  await page.waitForTimeout(2200);
  check(await page.getByRole("log").getByText(/No speech was detected/).count() === 0, "a cough is not answered either");
  await mood(page, "listening");
  await hear("I'm done");
  await page.getByLabel("Message Mira").waitFor({ state: "detached" });
  check(true, "“I'm done” ends it");
  await mood(page, "waiting");
  await page.waitForTimeout(700);
  await hear("hey mira");
  await mood(page, "listening");
  check(true, "and she still answers to her name");

  console.log("the round button");
  await page.locator("[data-mood=listening]").click();
  await a.shot("4-options");
  await page.getByRole("button", { name: "End conversation" }).click();
  await page.waitForFunction(() => !document.querySelector("[data-mood=listening]"));
  check(await page.getByLabel("Message Mira").isVisible(), "ending the conversation keeps the chat on screen");
  await page.waitForTimeout(400);
  await page.getByRole("button", { name: "Speak", exact: true }).click();
  await mood(page, "listening");
  check(true, "and one press starts it again");
  await page.keyboard.press("Escape");
  await page.getByLabel("Message Mira").waitFor({ state: "detached" });
  const orb = page.getByRole("button", { name: "Talk to Mira" });
  await orb.waitFor(); await page.waitForTimeout(600);
  const first = await orb.boundingBox();
  check(first.x > 1180 && first.y > 760, "it sits in the bottom right corner");
  await page.mouse.move(first.x + 30, first.y + 30); await page.mouse.down(); await page.mouse.move(700, 500, { steps: 12 }); await page.mouse.up();
  const moved = await orb.boundingBox();
  check(Math.abs(moved.x + 30 - 700) < 6 && Math.abs(moved.y + 30 - 500) < 6 && !(await page.getByRole("button", { name: "Talk now" }).isVisible()), `it can be moved, and moving is not pressing (${Math.round(moved.x + 30)}, ${Math.round(moved.y + 30)})`);
  await page.mouse.move(moved.x + 30, moved.y + 30); await page.mouse.down(); await page.mouse.move(5000, -900, { steps: 6 }); await page.mouse.up();
  const edge = await orb.boundingBox();
  check(edge.x + edge.width <= 1280 && edge.x > 1200 && edge.y >= 0 && edge.y < 20, "but not off the screen");
  await page.reload(); await orb.waitFor(); await page.waitForTimeout(700);
  const again = await orb.boundingBox();
  check(Math.abs(again.x - edge.x) < 3 && Math.abs(again.y - edge.y) < 3, "it is in the same place next time");
  await orb.click();
  await page.getByRole("switch", { name: "Listen for Hey Mira" }).click();
  await mood(page, "still");
  await a.shot("5-still");
  check(!(await page.evaluate(() => window.__micOpen())), "listening for her name can be stopped there, and the microphone is let go");
  await page.getByRole("switch", { name: "Listen for Hey Mira" }).click();
  await mood(page, "waiting");
  check(true, "and started again");

  console.log("a phone");
  const b = await person({ viewport: { width: 390, height: 780 }, isMobile: true, hasTouch: true }, false);
  await b.page.getByRole("button", { name: "Talk to Mira" }).tap();
  await b.page.getByRole("button", { name: "Talk now" }).tap();
  await mood(b.page, "listening");
  await b.hear("what is my cash balance");
  await mine(b.page).first().waitFor();
  await mood(b.page, "speaking");
  const typing = () => b.page.evaluate(() => document.activeElement?.tagName === "TEXTAREA");
  check(!(await typing()), "an answer does not bring up the keyboard");
  await b.page.waitForTimeout(300); await b.shot("6-phone");
  // An iPhone: the page keeps its size and the keyboard lies over the lower part.
  await b.page.evaluate(() => { const v = window.visualViewport; Object.defineProperty(v, "height", { configurable: true, get: () => 440 }); Object.defineProperty(v, "offsetTop", { configurable: true, get: () => 0 }); v.dispatchEvent(new Event("resize")); });
  await b.page.waitForTimeout(600); await b.shot("7-phone-keyboard");
  const box = await b.page.getByLabel("Message Mira").boundingBox();
  const lastLine = await b.page.getByRole("log").locator("li").last().boundingBox();
  check(box.y + box.height <= 440, "the message box rises above the keyboard");
  check(lastLine.y < box.y && lastLine.y + 20 > 0, "and the last answer is still in sight");
  check(await b.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "it fits");
  const meta = await b.page.locator("meta[name=viewport]").getAttribute("content");
  check(/interactive-widget=resizes-content/.test(meta), "on Android the page itself gets shorter");
} catch (e) { problems.push(`flow: ${e.message.split("\n").slice(0, 3).join(" ")}`); }
await browser.close();
console.log(problems.length ? `FAILED\n${problems.map((p) => `✗ problem ${p}`).join("\n")}` : "converse passed");
process.exit(problems.length ? 1 : 0);
