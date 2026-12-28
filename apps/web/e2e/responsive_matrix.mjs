/**
 * Comprehensive responsive + keyboard-shortcuts + full-route automated testbed:
 *
 *   KOSHAI_WEB_URL=http://localhost:3001 node e2e/responsive_matrix.mjs
 *
 * Tests Desktop (1440x900), Tablet (768x1024), and Mobile (375x812) across all routes,
 * exercises keyboard shortcuts (?, Ctrl+K, G+key chords), tests modal/drawer sizing,
 * checks console/page/HTTP errors, and verifies Sign out redirects cleanly to /login.
 */
import { chromium } from "playwright-core";
import { totp } from "./totp.mjs";

const BASE = process.env.KOSHAI_WEB_URL ?? "http://localhost:3001";
const email = `matrix-${Date.now()}@example.com`;
const password = "seven purple ledgers hum at dawn";

const ROUTES = [
  "/home",
  "/cash-plan",
  "/capture",
  "/approvals",
  "/reminders",
  "/ledger",
  "/ledger/accounts",
  "/reports",
  "/ledger/close",
  "/payables",
  "/receivables",
  "/cards",
  "/payroll",
  "/people",
  "/contracts",
  "/copilot",
  "/compliance",
  "/org",
  "/audit",
  "/trust",
  "/integrations",
  "/workflows",
  "/settings",
];

const VIEWPORTS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "mobile", width: 375, height: 812 },
];

const issues = [];
let lastTotpSlot = null;

async function freshCode(secret, page) {
  const slot = Math.floor(Date.now() / 30000);
  if (lastTotpSlot === slot) {
    await page.waitForTimeout(30000 - (Date.now() % 30000) + 300);
  }
  lastTotpSlot = Math.floor(Date.now() / 30000);
  return totp(secret);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  locale: "en-IN",
  timezoneId: "Asia/Kolkata",
});
const page = await context.newPage();

page.on("console", (msg) => {
  if (msg.type() === "error" && !/Failed to load resource.*(401|403|404|409|422)/.test(msg.text())) {
    issues.push(`console [${page.url()}]: ${msg.text()}`);
  }
});
page.on("pageerror", (err) => {
  issues.push(`pageerror [${page.url()}]: ${err.message}`);
});
page.on("response", (res) => {
  const status = res.status();
  const url = res.url();
  if (status >= 500 || (status === 404 && url.includes("/api/"))) {
    issues.push(`http ${status} [${url}]`);
  }
});

async function checkLayout(route, vpName) {
  const metrics = await page.evaluate(() => {
    const doc = document.documentElement;
    const vw = window.innerWidth;
    const docOverflow = doc.scrollWidth - vw;
    const header = document.querySelector("header");
    let headerOverflow = 0;
    const clippedButtons = [];
    if (header) {
      headerOverflow = header.scrollWidth - header.clientWidth;
      for (const btn of header.querySelectorAll("button, a")) {
        const rect = btn.getBoundingClientRect();
        if (rect.width > 0 && (rect.right > vw + 1 || rect.left < -1)) {
          clippedButtons.push(btn.getAttribute("aria-label") || btn.textContent?.trim() || "button");
        }
      }
    }
    return { vw, scrollWidth: doc.scrollWidth, docOverflow, headerOverflow, clippedButtons };
  });
  if (metrics.docOverflow > 1) {
    issues.push(`overflow [${vpName}] ${route}: scrollWidth=${metrics.scrollWidth} > innerWidth=${metrics.vw}`);
  }
  if (metrics.headerOverflow > 1 || metrics.clippedButtons.length > 0) {
    issues.push(`header-clip [${vpName}] ${route}: headerOverflow=${metrics.headerOverflow}, clipped=${metrics.clippedButtons.join(",")}`);
  }
}

try {
  // 0. Check public auth screens responsiveness first
  for (const authRoute of ["/login", "/signup"]) {
    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto(`${BASE}${authRoute}`);
      await page.waitForLoadState("networkidle");
      await checkLayout(authRoute, vp.name);
    }
  }
  console.log("✓ auth screens passed all viewports");

  // 1. Onboard fresh workspace on desktop
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${BASE}/signup`);
  await page.getByLabel("Your name").fill("Matrix Tester");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /Continue/ }).click();

  await page.getByText("Scan this code with the app").waitFor();
  await page.getByRole("button", { name: /scan right now/ }).click();
  await page.waitForLoadState("networkidle"); // development mode asks for the key twice; use the last one
  const secret = (await page.locator("code").first().innerText()).replace(/\s/g, "");
  await page.getByLabel(/6-digit code/).fill(await freshCode(secret, page));
  await page.getByText("Save these recovery codes now").waitFor();
  await page.getByLabel(/stored these codes/).check();
  await page.getByRole("button", { name: /Set up my workspace/ }).click();
  await page.waitForURL("**/onboarding");
  await page.getByLabel("What is the business called?").fill("Matrix FinTech Pvt Ltd");
  await page.getByRole("button", { name: /Open my books/ }).click();
  await page.waitForURL("**/home**");
  await page.waitForLoadState("networkidle");
  console.log("✓ workspace onboarded");

  // 2. Test keyboard shortcuts on desktop
  await page.locator("main").click({ position: { x: 10, y: 10 } });
  await page.keyboard.press("Shift+/");
  await page.getByText("Go to page (press G then key)").waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitem", { name: /^Keyboard shortcuts/ }).click();
  await page.getByText("Go to page (press G then key)").waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");

  await page.keyboard.press("g");
  await page.keyboard.press("p");
  await page.waitForURL("**/payables");

  await page.keyboard.press("g");
  await page.keyboard.press("g");
  await page.waitForURL("**/org");

  await page.keyboard.press("g");
  await page.keyboard.press("o");
  await page.waitForURL("**/copilot");

  // Open command palette and open Shortcuts from it
  await page.keyboard.press("Control+k");
  await page.getByPlaceholder("Jump to, or ask the copilot…").fill("shortcuts");
  await page.getByText("Keyboard shortcuts").first().click();
  await page.getByText("Go to page (press G then key)").waitFor();
  await page.keyboard.press("Escape");
  console.log("✓ keyboard shortcuts (? + G chords + Ctrl+K) passed");

  // 3. Sweep all 21 routes across Desktop, Tablet, Mobile
  for (const vp of VIEWPORTS) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    for (const route of ROUTES) {
      await page.goto(`${BASE}${route}`);
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(150);
      await checkLayout(route, vp.name);
    }
    console.log(`✓ viewport ${vp.name} (${vp.width}x${vp.height}): checked ${ROUTES.length} routes`);
  }

  // 4. Mobile-specific interactive checks (375x812): drawer, shortcuts modal, capture sheet
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto(`${BASE}/home`);
  await page.waitForLoadState("networkidle");

  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Close navigation" }).waitFor();
  await page.getByRole("button", { name: "Close navigation" }).click();

  await page.getByRole("button", { name: "Account menu" }).click(); // no keyboard button on phones
  await page.getByRole("menuitem", { name: /^Keyboard shortcuts/ }).click();
  await page.getByText("Go to page (press G then key)").waitFor();
  await checkLayout("/home#shortcuts-dialog", "mobile");
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Talk to Mira" }).click();
  await page.getByRole("button", { name: "Type", exact: true }).click();
  await page.getByLabel("Message Mira").waitFor();
  await checkLayout("/home#capture-dock", "mobile");
  await page.keyboard.press("Escape");
  console.log("✓ mobile interactive overlays (drawer, shortcuts modal, capture sheet) passed");

  // 5. Sign out test -> /login
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitem", { name: /^Sign out On this/ }).click();
  await page.waitForURL("**/login**", { timeout: 10000 });
  console.log("✓ sign out -> /login redirect passed");
} catch (err) {
  issues.push(`exception: ${err.stack || err.message}`);
} finally {
  await browser.close();
}

if (issues.length) {
  console.error("\nISSUES FOUND:\n" + issues.map((i) => `  - ${i}`).join("\n"));
  process.exit(1);
}
console.log("\nALL RESPONSIVENESS + SHORTCUTS + ROUTE MATRIX CHECKS PASSED!");
