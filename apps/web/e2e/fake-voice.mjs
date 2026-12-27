/**
 * Voice without a microphone or Sarvam credits. The app's own recorder runs for real on a silent microphone:
 * hear("...") makes a sound on it, and the clip the app then sends is answered with those words; hear("") is a cough or a door.
 * What Mira would say aloud is collected in `voice.spoken`.
 */
const tone = () => { const n = 1600, b = Buffer.alloc(44 + n * 2); b.write("RIFF", 0); b.writeUInt32LE(36 + n * 2, 4); b.write("WAVEfmt ", 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(16000, 24); b.writeUInt32LE(32000, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write("data", 36); b.writeUInt32LE(n * 2, 40); return b.toString("base64"); };

/** "Hey Mira" is on by default and keeps the microphone open, so suites that test something else start with it off. */
export async function fakeVoice(context, base, { wake = false } = {}) {
  if (!wake) await context.addInitScript(() => { if (window.localStorage.getItem("koshai.kosh.wake") === null) window.localStorage.setItem("koshai.kosh.wake", "0"); });
  const voice = { spoken: [], clips: 0 };
  let words = "";
  await context.addInitScript(() => {
    let ctx, gain;
    const live = new Set();
    window.__micOpen = () => [...live].some((t) => t.readyState === "live");
    window.__sound = (ms) => { gain.gain.value = 0.9; setTimeout(() => { gain.gain.value = 0; }, ms); };
    navigator.mediaDevices.getUserMedia = async () => {
      if (!ctx) { ctx = new AudioContext(); gain = ctx.createGain(); gain.gain.value = 0; const o = ctx.createOscillator(); o.connect(gain); o.start(); }
      await ctx.resume();
      const out = ctx.createMediaStreamDestination();
      gain.connect(out);
      out.stream.getTracks().forEach((t) => live.add(t));
      return out.stream;
    };
  });
  await context.route("**/api/**/auth/session", async (route) => {
    const r = await route.fetch();
    const body = await r.json().catch(() => null);
    await route.fulfill(body?.ai_provider ? { response: r, json: { ...body, ai_provider: "sarvam" } } : { response: r });
  });
  await context.route("**/assistant/transcribe", (route) => { voice.clips += 1; return words ? route.fulfill({ json: { text: words } }) : route.fulfill({ status: 422, json: { error: { code: "empty_transcript", message: "No speech was detected." } } }); });
  await context.route("**/assistant/turn/voice", async (route) => {
    const headers = { ...route.request().headers(), "content-type": "application/json" };
    delete headers["content-length"];
    const session = /name="session_id"\r\n\r\n([0-9a-f-]{36})/.exec(route.request().postDataBuffer()?.toString("latin1") ?? "")?.[1] ?? null;
    const r = await route.fetch({ url: `${base}/api/v1/assistant/turn`, method: "POST", headers, postData: JSON.stringify({ text: words, session_id: session }) });
    await route.fulfill({ response: r, json: { ...(await r.json()), transcript: words, language: "en-IN" } });
  });
  await context.route("**/assistant/speak", async (route) => {
    const r = await route.fetch();
    const body = await r.json();
    voice.spoken.push(body.text ?? "");
    await route.fulfill({ json: { language: "en-IN", ...body, audio_base64: tone(), mime: "audio/wav" } });
  });
  voice.on = (page) => ({
    listening: () => page.waitForFunction(() => window.__micOpen(), null, { timeout: 9000 }),
    hear: async (text) => { words = text; await page.waitForTimeout(200); await page.evaluate(() => window.__sound(700)); },
  });
  return voice;
}
