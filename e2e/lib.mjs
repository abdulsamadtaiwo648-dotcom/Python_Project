// Shared helpers for the browser checks in e2e/. Every suite runs on a phone-sized screen (390px).
//
//   BASE_URL=http://localhost:8000 OWNER_EMAIL=... OWNER_PASSWORD=... node e2e/money.e2e.mjs
//
// Suites exit non-zero when a check fails or the page throws an error. A check that
// needs a second account (for example a fresh owner with no website) is reported as
// skipped when its environment variables are not set, not as a pass.

import { chromium } from "playwright";

export const BASE = (process.env.BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export function owner() {
  const email = process.env.OWNER_EMAIL;
  const password = process.env.OWNER_PASSWORD;
  if (!email || !password) {
    console.error("Set OWNER_EMAIL and OWNER_PASSWORD.");
    process.exit(2);
  }
  return { email, password };
}

export function makeRun(name) {
  let failures = 0;
  let skipped = 0;
  const check = (label, ok, detail = "") => {
    console.log(ok ? "PASS" : "FAIL", label, detail ? `(${detail})` : "");
    if (!ok) failures++;
  };
  const skip = (label, reason) => {
    console.log("SKIP", label, `(${reason})`);
    skipped++;
  };
  const finish = (pageErrors = []) => {
    if (pageErrors.length) check("no page errors", false, pageErrors.join("; "));
    else check("no page errors", true);
    console.log(`\n${name}: ${failures === 0 ? "all checks passed" : `${failures} check(s) failed`}${skipped ? `, ${skipped} skipped` : ""}.`);
    process.exit(failures === 0 ? 0 : 1);
  };
  return { check, skip, finish };
}

/** Opens a browser and a phone-sized page, with page errors collected. */
export async function openPhone() {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));
  return { browser, context, page, pageErrors };
}

export async function signIn(page, { email, password }) {
  await page.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await page.fill("input[type=email]", email);
  await page.fill("input[type=password]", password);
  await page.click("button[type=submit]");
  await page.waitForURL((u) => !u.toString().includes("/login"), { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(500);
  return !page.url().includes("/login");
}

/** The first naira amount in a piece of text, as a number (-₦1,500 is -1500). */
export function naira(text) {
  const m = /(-?)₦([\d,]+(?:\.\d+)?)/.exec(text || "");
  if (!m) return null;
  const value = Number(m[2].replace(/,/g, ""));
  return m[1] ? -value : value;
}

/** The "Cash at hand" amount shown on the current page, read from the nearest block that holds it. */
export async function cashAtHand(page) {
  const text = await page.evaluate(() => {
    const label = [...document.querySelectorAll("p, span, dt, div, h2, h3")]
      .reverse()
      .find((el) => el.childElementCount === 0 && el.textContent.trim() === "Cash at hand");
    let node = label || null;
    for (let i = 0; i < 4 && node; i++) {
      if (/₦/.test(node.textContent)) return node.textContent;
      node = node.parentElement;
    }
    return "";
  });
  return naira(text);
}
