/**
 * Mira end to end, in a real browser, against a running stack (no Sarvam key needed):
 *
 *   node e2e/kosh.mjs [--shots <dir>]
 *
 * One window logs and answers: slot by slot entry with "bhool gaya", a question in the middle, off-topic
 * handling up to the flag, "Hey Mira" and a spoken conversation (the microphone is scripted, see fake-voice.mjs),
 * and the Sarvam voice path (audio in, audio out) with the two voice endpoints stubbed.
 */
import { chromium } from "playwright-core";
import { openMira } from "./open-mira.mjs";
import { mkdirSync } from "node:fs";
import { fakeVoice } from "./fake-voice.mjs";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const i = process.argv.indexOf("--shots");
const SHOTS = i > 0 ? process.argv[i + 1] : null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const problems = [];
let step = 0;

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN", timezoneId: "Asia/Kolkata", permissions: ["microphone"] });
const voice = await fakeVoice(context, BASE, { wake: true });
const page = await context.newPage();
const { hear, listening } = voice.on(page);
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
async function shot(name) {
  step += 1;
  await page.waitForTimeout(400);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${String(step).padStart(2, "0")}-${name}.png` });
  console.log(`  ✓ ${name}`);
}
const bubbles = page.locator("[role=log] li:has(> div)");
const last = () => bubbles.last();
const expect = async (pattern, why) => { await last().getByText(pattern).first().waitFor({ timeout: 15000 }).catch(async () => { throw new Error(`${why}: got "${(await last().innerText()).slice(0, 200)}"`); }); };
async function tell(text) {
  const n = await bubbles.count();
  const box = page.getByLabel("Message Mira");
  await box.fill(text);
  await box.press("Enter");
  await page.waitForFunction((k) => document.querySelectorAll("[role=log] li").length >= k + 2, n, { timeout: 20000 });
  await page.waitForTimeout(150);
}

try {
  console.log("sign up");
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(`kosh-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");

  console.log("dedh lakh de do: one question at a time");
  await openMira(page);
  await page.getByText("How may I help you?").waitFor();
  await shot("empty");
  await tell("dedh lakh de do");
  await expect(/1,50,000/, "amount repeated back");
  await page.getByRole("list", { name: "Details for this entry" }).getByText("needed").first().waitFor();
  await shot("asks-account");
  await tell("bhool gaya");
  await expect(/options hain/, "forgot lists the options");
  await shot("options");
  await tell("what is my cash balance?");
  await expect(/entry par|back to your entry/, "a question in the middle is answered, then resumed");
  await shot("question-in-the-middle");
  await page.getByRole("group", { name: "Options" }).getByRole("button").first().click();
  await page.waitForTimeout(900);
  await tell("AWS hosting");
  await page.getByRole("article").getByText("₹1,50,000.00").first().waitFor();
  await shot("read-back");
  await tell("haan");
  await expect(/Ho gaya|Done/, "posted after yes");
  await page.getByRole("article").getByText("Posted to the ledger.").waitFor();
  await shot("posted");

  console.log("asking, and staying on topic");
  await tell("do you know the TDS rule for rent?");
  await page.getByText(/Figures checked|Template fallback/).first().waitFor();
  await shot("answer");
  await tell("tell me a joke");
  await expect(/outside what I can help with/, "off topic declined");
  await tell("no I am in topic");
  await expect(/double-check/, "appeal is re-checked");
  await tell("because I like jokes");
  await expect(/checked again/, "still off topic");
  await tell("who won the cricket match?");
  await tell("sing me a bollywood song");
  await expect(/flagged this conversation/, "flagged");
  await shot("flagged");
  await tell("what is my cash balance?");
  await expect(/₹|rupee|Cash/i, "real questions still work after a flag");

  console.log("opening Mira starts fresh; past conversations are kept, found, carried on and deleted");
  const asked = { click: () => openMira(page) };
  const empty = page.getByText("How may I help you?");
  const past = page.getByRole("region", { name: "Past conversations" });
  await page.keyboard.press("Escape");
  await asked.click();
  await empty.waitFor();
  await tell("paid 9000 for a desk");
  await page.keyboard.press("Escape");
  await asked.click();
  await empty.waitFor(); // fresh again, with a way back to the half-done entry
  await page.getByRole("button", { name: /Carry on with an unfinished entry/ }).waitFor();
  await shot("fresh-with-carry-on");
  await page.getByRole("button", { name: /Carry on with an unfinished entry/ }).click();
  await bubbles.filter({ hasText: "paid 9000 for a desk" }).waitFor();
  await page.getByRole("list", { name: "Details for this entry" }).waitFor();
  await page.goto(`${BASE}/copilot`);
  await page.getByRole("button", { name: "Past conversations" }).click();
  await past.getByRole("listitem").nth(1).waitFor();
  await shot("past-conversations");
  await page.getByLabel("Search past conversations").fill("cricket");
  await page.waitForFunction(() => document.querySelectorAll('section[aria-label="Past conversations"] li').length === 1, null, { timeout: 8000 });
  await past.getByRole("listitem").getByRole("button").first().click();
  await bubbles.filter({ hasText: "who won the cricket match?" }).waitFor();
  await bubbles.filter({ hasText: "dedh lakh de do" }).waitFor(); // from the first line, not just the last few
  await page.getByText(/Figures checked|Template fallback/).first().waitFor();
  await tell("what is my cash balance?");
  await expect(/₹|rupee|Cash/i, "an old conversation carries on");
  await shot("carried-on");
  await page.getByRole("button", { name: "Past conversations" }).click();
  await past.getByRole("button", { name: /Delete conversation: paid 9000/ }).click();
  await past.getByRole("button", { name: "Delete", exact: true }).click();
  await page.getByText("Conversation deleted").waitFor();
  if (await past.getByText("paid 9000 for a desk").count()) problems.push("the deleted conversation is still listed");

  console.log("hey mira");
  await page.goto(`${BASE}/home`);
  await openMira(page);
  await page.getByRole("button", { name: "Voice settings" }).click();
  if (!await page.getByRole("switch", { name: "Listen for Hey Mira" }).isChecked()) problems.push("Hey Mira should be on from the start");
  const speaker = page.getByLabel("Mira’s voice");
  if (await speaker.inputValue() !== "simran") problems.push("Mira should have a woman's voice from the start");
  await speaker.selectOption("aparna");    // checked below, where she speaks
  await shot("voice-settings");
  await page.keyboard.press("Escape");
  await page.getByLabel("Message Mira").waitFor({ state: "detached" });
  await listening();
  await hear("the cost of the coach was high");
  await page.waitForTimeout(3200);
  if (voice.clips !== 1) problems.push(`one overheard sentence should be one clip, not ${voice.clips}`);
  if (await page.getByLabel("Message Mira").count()) problems.push("ordinary talk opened the window");
  await listening();
  await hear(""); // a door: no words in it, and she must not go deaf for a while after it
  await page.waitForTimeout(3200);
  await listening();
  await hear("hey mira");
  await page.getByTestId("wake-flash").getByText("Yes, I'm listening").waitFor({ timeout: 9000 });
  if (SHOTS) for (const ms of [150, 250, 400]) { await page.waitForTimeout(ms); await page.screenshot({ path: `${SHOTS}/wake-${ms}.png` }); }
  await page.getByTestId("wake-flash").waitFor({ state: "detached", timeout: 5000 });
  await page.getByText("Listening…").waitFor({ timeout: 8000 });
  await shot("woken");
  await listening();
  await hear("paid 5000 for office chairs");
  await bubbles.nth(1).waitFor();
  await listening(); // hands-free: it asked something, so it listens again
  await page.getByText("Listening…").waitFor();
  if (!await page.getByRole("group", { name: "Options" }).getByRole("button", { name: /Cash on Hand/ }).isVisible()) problems.push("the choices vanish while she listens");
  if (!voice.spoken.at(-1)?.includes("Cash on Hand")) problems.push("the choices were not said aloud");
  await shot("choices-while-listening");
  await hear("cash");
  await page.waitForFunction(() => document.querySelectorAll("[role=log] li").length >= 4, null, { timeout: 8000 });
  await shot("spoken-conversation");
  const said = voice.spoken;
  if (!said.length) problems.push("Mira did not answer aloud");
  if (said.some((s) => /₹/.test(s))) problems.push(`spoken text has symbols: ${said}`);
  await page.keyboard.press("Escape");

  console.log("hey mira and the question in one breath");
  await page.getByLabel("Message Mira").waitFor({ state: "detached" });
  await listening();
  await hear("He mera kaam ho gaya"); // sounds a little like her name, and is only talk
  await page.waitForTimeout(3200);
  if (await page.getByTestId("wake-flash").count() || await page.getByLabel("Message Mira").count()) problems.push("words that only resemble her name woke her");
  await listening();
  await hear("Hey Meera, what is my cash balance");
  await bubbles.filter({ hasText: "what is my cash balance" }).first().waitFor({ timeout: 8000 });
  await shot("one-breath");

  console.log("hey mira with the conversation still open carries on with it");
  await page.getByRole("button", { name: "Read aloud" }).waitFor({ timeout: 8000 });
  const before = await bubbles.count();
  await listening();
  await hear("Hello Mira, who owes me money");
  await bubbles.filter({ hasText: "who owes me money" }).first().waitFor({ timeout: 8000 });
  if (await bubbles.count() <= before) problems.push("her name started a new conversation instead of carrying on");
  await page.keyboard.press("Escape");

  console.log("asking her to exit closes the window");
  await openMira(page);
  await page.getByLabel("Message Mira").fill("हाँ अभी exit कर दो, बंद करो इसे।");
  await page.getByLabel("Message Mira").press("Enter");
  await page.getByLabel("Message Mira").waitFor({ state: "hidden", timeout: 8000 }).catch(() => problems.push("she stayed open after being asked to exit"));
  await page.getByText(/band kar rahi hoon/).first().waitFor({ timeout: 5000 });

  console.log("sarvam voice path (stubbed endpoints)");
  const wav = () => { const n = 1600; const b = Buffer.alloc(44 + n * 2); b.write("RIFF", 0); b.writeUInt32LE(36 + n * 2, 4); b.write("WAVEfmt ", 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(16000, 24); b.writeUInt32LE(32000, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write("data", 36); b.writeUInt32LE(n * 2, 40); return b.toString("base64"); };
  let voiceTurns = 0;
  let speaks = 0;
  await page.route("**/assistant/turn/voice", (route) => { voiceTurns += 1; return route.fulfill({ json: { session_id: "00000000-0000-4000-8000-000000000001", kind: "answer", reply: "Your cash is fine.", transcript: "how is my cash", speech: { text: "x", language: "en-IN" }, options: [], quick_replies: [], draft: null, progress: [], answer: null, expects_reply: false, flagged: false } }); });
  await page.route("**/assistant/speak", (route) => { speaks += 1; if (route.request().postDataJSON().voice !== "aparna") problems.push("the chosen voice is not the one asked for"); return route.fulfill({ json: { text: "x", language: "en-IN", audio_base64: wav(), mime: "audio/wav" } }); });
  await page.evaluate(() => { window.localStorage.setItem("koshai.kosh.wake", "0"); const play = HTMLMediaElement.prototype.play; window.__played = []; HTMLMediaElement.prototype.play = function () { window.__played.push(this.src.slice(0, 5)); this.addEventListener("ended", () => window.__played.push("ended")); return play.call(this); }; });
  await page.reload();
  await page.getByRole("heading", { level: 1 }).waitFor();
  await page.evaluate(() => { const play = HTMLMediaElement.prototype.play; window.__played = []; HTMLMediaElement.prototype.play = function () { window.__played.push(this.src.slice(0, 5)); this.addEventListener("ended", () => window.__played.push("ended")); return play.call(this); }; });
  await page.mouse.click(5, 700);
  await page.keyboard.down("Space");
  await page.getByText("Listening…").waitFor();
  await hear("how is my cash");
  await page.waitForTimeout(1500);
  await shot("push-to-talk");
  await page.keyboard.up("Space");
  await page.getByText("Your cash is fine.").waitFor();
  await page.waitForFunction(() => window.__played.includes("ended"), null, { timeout: 8000 });
  if (voiceTurns !== 1 || speaks !== 1) problems.push(`expected 1 voice turn and 1 speech, got ${voiceTurns}/${speaks}`);
  await shot("sarvam-voice");
} catch (error) {
  problems.push(`flow: ${error.message.split("\n")[0]}`);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/failure.png` }).catch(() => undefined);
} finally {
  await browser.close();
}

if (problems.length) {
  console.error("\nFAILED:\n" + problems.map((p) => `  - ${p}`).join("\n"));
  process.exit(1);
}
console.log("\nkosh e2e passed");
