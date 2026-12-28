/** The guide: node e2e/guide.mjs [--shots <dir>]. Public, searchable, and every link leads somewhere real. */
import { chromium } from "playwright-core";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const SHOTS = at > 0 ? process.argv[at + 1] : null;
const problems = [];
const check = (ok, why) => { if (ok) console.log(`  ✓ ${why}`); else problems.push(why); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  for (const [name, width, scheme] of [["wide", 1440, "light"], ["phone", 390, "dark"]]) {
    const page = await (await browser.newContext({ viewport: { width, height: 900 }, colorScheme: scheme, locale: "en-IN" })).newPage();
    page.setDefaultTimeout(8000);
    page.on("pageerror", (e) => problems.push(`${name}: ${e.message}`));
    await page.goto(`${BASE}/guide`);
    await page.getByRole("heading", { level: 1 }).waitFor();
    check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${name}: nothing sticks out sideways`);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/guide-${name}.png` });
    await page.getByLabel("Search the guide").fill("whatsapp");
    check(await page.locator("article").count() === 1, `${name}: search finds the one topic about WhatsApp`);
    await page.getByLabel("Search the guide").fill("zzz");
    await page.getByText(/Nothing here matches/).waitFor();
  }
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-IN" })).newPage();
  page.setDefaultTimeout(8000);
  await signUp(page, BASE, "guide");
  await page.getByRole("link", { name: "How to use KoshAI" }).first().click();
  await page.waitForURL("**/guide");
  const links = await page.locator("article > a").evaluateAll((all) => all.map((a) => a.getAttribute("href")).filter((h) => h !== "/signup" && h !== "/try"));
  for (const href of new Set(links)) {
    await page.goto(BASE + href);
    await page.locator("main h1").first().waitFor();
    if (await page.getByText("This page isn't in the books").count()) problems.push(`${href} does not exist`);
  }
  check(links.length > 12, `${links.length} links open`);
} catch (error) {
  problems.push(error.message.split("\n")[0]);
} finally {
  await browser.close();
}
if (problems.length) { console.log(problems.map((p) => `  ✗ ${p}`).join("\n")); process.exit(1); }
console.log("\nAll good.");
