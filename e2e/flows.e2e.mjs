// Browser checks for the sales flows that people use every day, on a phone-sized screen.
//
//   BASE_URL=http://localhost:8000 OWNER_EMAIL=owner@example.com OWNER_PASSWORD=... \
//     node e2e/flows.e2e.mjs
//
// Needs Playwright with a Chromium build (npm i -D playwright, then npx playwright install chromium).
// Creates its own product and sale on the owner's business, and deletes the sale at the end.
// Exits non-zero when any check fails or the page throws an error.

import { chromium } from "playwright";

const BASE = (process.env.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const OWNER = { email: process.env.OWNER_EMAIL, password: process.env.OWNER_PASSWORD };
if (!OWNER.email || !OWNER.password) {
  console.error("Set OWNER_EMAIL and OWNER_PASSWORD.");
  process.exit(2);
}

let failures = 0;
const check = (label, ok, detail = "") => {
  console.log(ok ? "PASS" : "FAIL", label, detail ? `(${detail})` : "");
  if (!ok) failures++;
};

const stamp = Date.now();
const customer = `E2E Customer ${stamp}`;
const product = `E2E Bag ${stamp}`;

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: false });
const page = await context.newPage();
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(e.message));

async function signIn() {
  await page.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await page.fill("#login-email", OWNER.email);
  await page.fill("#login-password", OWNER.password);
  await page.click("button.login-submit");
  await page.waitForURL((u) => !u.toString().includes("/login"), { timeout: 15000 }).catch(() => {});
}

// Creates a product and a part-paid sale (total 5,000, paid 1,000) through the same API the app uses.
async function createOwingSale() {
  return page.evaluate(async ({ product, customer }) => {
    const session = await (await fetch("/api/session", { credentials: "same-origin" })).json();
    const headers = { "Content-Type": "application/json", "X-CSRFToken": session.csrf_token };
    const created = await (await fetch("/api/inventory-presets", {
      method: "POST", credentials: "same-origin", headers,
      body: JSON.stringify({ item_name: product, price: 5000, stock: 10 }),
    })).json();
    const sale = await (await fetch("/api/checkout", {
      method: "POST", credentials: "same-origin", headers,
      body: JSON.stringify({
        checkout_id: `e2e-${Date.now()}`, amount_paid: 1000, customer_name: customer, payment_mode: "Cash",
        items: [{ inventory_item_id: created.preset.id, quantity: 1 }],
      }),
    })).json();
    return { status: sale.status, receiptId: sale.receipt_id };
  }, { product, customer });
}

const cardFor = (name) => page.locator(`.ui-swipe-row:has(article.sale-card:has-text("${name}"))`);

try {
  await signIn();
  check("owner signs in", !page.url().includes("/login"));

  const made = await createOwingSale();
  check("test sale is created", made.status === "success", made.receiptId || "");

  await page.goto(`${BASE}/sales`, { waitUntil: "networkidle" });
  const card = cardFor(customer);
  await card.locator("article.sale-card").waitFor({ timeout: 15000 });
  check("sale shows on the Sales list", true);
  check("sale shows as owing", (await card.textContent()).includes("still owed"));

  // Record payment: the sheet opens, the payment is saved, and the balance falls.
  const paid = page.waitForResponse((r) => r.url().includes("/update_payment/") && r.request().method() === "POST");
  await card.locator(".btn-settle-debt").click();
  await page.locator("#settle-debt-amount").waitFor({ timeout: 5000 });
  await page.fill("#settle-debt-amount", "1000");
  await page.locator("#settle-debt-amount").locator("xpath=ancestor::form").locator("button[type=submit]").click();
  const response = await paid;
  const body = await response.json().catch(() => ({}));
  check("Record payment saves the payment", response.status() === 200 && body.applied_amount === 1000, `balance ${body.balance_owed}`);
  await page.waitForTimeout(800);
  check("payment sheet closes", (await page.locator("#settle-debt-amount").count()) === 0);
  check("balance on the card is updated", (await cardFor(customer).textContent()).includes("3,000 still owed") ||
    (await cardFor(customer).textContent()).includes("₦3,000 still owed"));

  // Receipt: a print window opens with the customer's details.
  const popupPromise = page.waitForEvent("popup", { timeout: 5000 }).catch(() => null);
  await cardFor(customer).locator('button:has-text("Receipt")').click();
  const popup = await popupPromise;
  check("Receipt opens a print window", !!popup);
  if (popup) {
    await popup.waitForLoadState().catch(() => {});
    const text = await popup.textContent("body");
    check("receipt shows the customer", text.includes(customer));
    await popup.close();
  }

  // Swipe: dragging a card to the left reveals Edit and Delete.
  const row = cardFor(customer);
  const box = await row.boundingBox();
  const y = box.y + 40;
  const startX = box.x + box.width - 60;
  await page.mouse.move(startX, y);
  await page.mouse.down();
  for (let i = 1; i <= 10; i++) {
    await page.mouse.move(startX - i * 12, y);
    await page.waitForTimeout(16);
  }
  await page.mouse.up();
  await page.waitForTimeout(400);
  check("swipe reveals the row actions", (await row.evaluate((el) => el.style.transform)) === "translateX(-144px)");
  // Tapping the card closes the actions again.
  await page.mouse.move(startX - 120, y);
  await page.mouse.down();
  await page.mouse.up();
  await page.waitForTimeout(400);
  check("tapping closes the revealed actions", (await row.evaluate((el) => el.style.transform)) === "translateX(0px)");

  // Delete with Undo: the card goes at once, and is really deleted after the 5 seconds.
  const deleted = page.waitForResponse((r) => r.url().includes("/api/income/") && r.request().method() === "DELETE", { timeout: 12000 });
  await cardFor(customer).locator('button:has-text("Delete")').first().click();
  await page.waitForTimeout(300);
  check("deleted sale leaves the list at once", (await cardFor(customer).count()) === 0);
  check("Undo is offered", (await page.locator('button:has-text("Undo")').count()) > 0);
  const del = await deleted;
  check("sale is deleted on the server after the Undo window", del.status() === 200);

  check("no page errors", pageErrors.length === 0, pageErrors.join("; "));
} catch (err) {
  check("flow finished without an exception", false, err.message.split("\n")[0]);
} finally {
  await browser.close();
}

console.log(failures === 0 ? "\nAll checks passed." : `\n${failures} check(s) failed.`);
process.exit(failures === 0 ? 0 : 1);
