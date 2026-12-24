/** The Sarvam credit panel and model selector: node e2e/credits.mjs [--shots <dir>]. Needs a key in .env, but spends nothing. */
import { chromium } from "playwright-core";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN" })).newPage();
page.setDefaultTimeout(15000);
let failed = "";
try {
  await signUp(page, BASE, "credits");
  const chip = page.getByRole("button", { name: /^Sarvam credits/ });
  const select = page.getByLabel("Model for written answers");
  await chip.click();
  if ((await select.inputValue()) !== "sarvam-105b") throw new Error("the default model should be Sarvam 105B");
  const saved = page.waitForResponse((r) => r.url().endsWith("/assistant/model") && r.ok());
  await select.selectOption("sarvam-105b-conversations");
  await saved;
  await page.reload();
  await chip.click();
  await page.waitForFunction(() => document.querySelector("#chat-model")?.value === "sarvam-105b-conversations");
  await page.getByText(/at \d+% \(₹[\d,.]+\)/).waitFor();
  await page.getByRole("button", { name: "Added credits? Update the balance" }).click();
  await page.getByLabel("Credits left now").fill("1089.79");
  if (at > 0) await page.screenshot({ path: `${process.argv[at + 1]}/credits-balance.png`, clip: { x: 760, y: 0, width: 680, height: 620 } });
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByText(/left of ₹1,089\.79/).waitFor();
  for (const [percent, amount] of [["90", "980.81"], ["80", "871.83"]]) {
    await page.getByLabel("Stop at % spent").fill(percent);
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await page.getByText(`at ${percent}% (₹${amount}) spent`).waitFor();
  }
  await page.waitForTimeout(500);
  if (at > 0) await page.screenshot({ path: `${process.argv[at + 1]}/credits.png`, clip: { x: 760, y: 0, width: 680, height: 700 } });
} catch (err) { failed = err.message; }
await browser.close();
console.log(failed ? `FAILED ${failed}` : "credits panel passed");
process.exit(failed ? 1 : 0);
