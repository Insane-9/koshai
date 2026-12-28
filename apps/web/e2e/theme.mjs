/** The theme button on every kind of page: node e2e/theme.mjs [--shots <dir>] */
import { chromium } from "playwright-core";
import { signUp } from "./signup.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3000";
const at = process.argv.indexOf("--shots");
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 320, height: 720 }, locale: "en-IN", colorScheme: "light" });
const page = await context.newPage();
page.setDefaultTimeout(20000);
const dark = () => page.evaluate(() => document.documentElement.classList.contains("dark"));
const choose = async (name) => {
  const inside = page.getByRole("button", { name: "Account menu" }); // in the app the theme is in the account menu
  await page.getByRole("button", { name: "Theme", exact: true }).or(page.getByRole("button", { name: "Account menu" })).waitFor();
  if (await inside.isVisible()) {
    await inside.click();
    await page.getByRole("menuitemradio", { name }).click();
    await page.keyboard.press("Escape");
  } else {
    await page.getByRole("button", { name: "Theme", exact: true }).click();
    await page.getByRole("menuitemradio", { name }).click();
  }
  await page.waitForFunction((want) => document.documentElement.classList.contains("dark") === want, name === "Dark");
};
const check = async (path) => {
  await page.goto(BASE + path);
  await page.getByRole("button", { name: "Theme", exact: true }).or(page.getByRole("button", { name: "Account menu" })).waitFor();
  const extra = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (extra > 0) throw new Error(`${path} is ${extra}px too wide on a phone`);
  if (!(await dark())) throw new Error(`${path} forgot the dark theme`);
  await choose("Light");
  await choose("Dark");
  if (at > 0) await page.screenshot({ path: `${process.argv[at + 1]}/theme${path.replaceAll("/", "-")}.png` });
};
let failed = "";
try {
  await page.goto(BASE);
  await choose("Dark");
  for (const path of ["/", "/login", "/signup", "/forgot-password", "/sign", "/offline", "/no-such-page", "/connect/callback"]) await check(path);
  await signUp(page, BASE, "theme");
  for (const path of ["/home", "/settings"]) await check(path);
} catch (err) { failed = err.message; }
await browser.close();
console.log(failed ? `FAILED ${failed}` : "theme passed");
process.exit(failed ? 1 : 0);
