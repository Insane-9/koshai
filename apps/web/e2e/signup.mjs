/** A fresh founder workspace, through the real sign-up with two-factor. */
import { totp } from "./totp.mjs";

export async function signUp(page, BASE, prefix) {
  const email = `${prefix}-${Date.now()}@example.com`;
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Asha Verma");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill("seven purple ledgers hum at dawn");
  await page.getByRole("button", { name: /Continue/ }).click();
  const cannotScan = page.getByRole("button", { name: /scan right now/ }); // on a computer
  const notOpened = page.getByRole("button", { name: /didn.t open/ }); // on a phone
  await cannotScan.or(notOpened).first().click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Verma Labs Private Limited");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  return { email, password: "seven purple ledgers hum at dawn", secret };
}
