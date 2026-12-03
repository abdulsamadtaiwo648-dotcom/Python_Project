// Money checks at 390px: an expense paid from an account shows in the Expenses list and
// that account's statement, and money in moves Cash at hand the same way on Home and on
// Money > Accounts.
//
//   BASE_URL=... OWNER_EMAIL=... OWNER_PASSWORD=... node e2e/money.e2e.mjs
//
// The owner needs at least two accounts (the expense form only asks "Paid from" then).

import { BASE, owner, makeRun, openPhone, signIn, cashAtHand } from "./lib.mjs";

const { check, skip, finish } = makeRun("money");
const stamp = Date.now();
const EXPENSE = { amount: 2500, what: `E2E generator fuel ${stamp}` };
const MONEY_IN = 1000;
const ACCOUNT = "Opay";

const { browser, page, pageErrors } = await openPhone();
try {
  check("owner signs in", await signIn(page, owner()));

  // Cash at hand before anything is recorded, on Home and on Money > Accounts.
  await page.goto(`${BASE}/dashboard`, { waitUntil: "networkidle" });
  const homeBefore = await cashAtHand(page);
  check("Cash at hand shows on Home", homeBefore !== null, homeBefore === null ? "" : `₦${homeBefore}`);

  await page.goto(`${BASE}/money`, { waitUntil: "networkidle" });
  await page.getByRole("tab", { name: "Accounts", exact: true }).first().click();
  await page.waitForTimeout(600);
  const accountsBefore = await cashAtHand(page);
  check("Cash at hand shows on Money > Accounts", accountsBefore !== null);
  check("Home and Accounts agree before any change", homeBefore === accountsBefore, `${homeBefore} vs ${accountsBefore}`);

  // Money in, received into the Opay account.
  await page.goto(`${BASE}/money-in`, { waitUntil: "networkidle" });
  await page.getByRole("button", { name: "Record money in" }).first().click();
  await page.fill("#money-in-amount", String(MONEY_IN));
  const accountOption = await page.locator("#money-in-account option").evaluateAll((opts, name) => {
    const o = opts.find((x) => x.textContent.includes(name));
    return o ? o.value : "";
  }, ACCOUNT);
  check(`"Received into" offers ${ACCOUNT}`, accountOption !== "");
  await page.selectOption("#money-in-account", accountOption);
  const savedMoneyIn = page.waitForResponse((r) => r.url().endsWith("/api/money-in") && r.request().method() === "POST");
  await page.locator("#money-in-amount").locator("xpath=ancestor::form").locator("button[type=submit]").click();
  check("money in is saved", (await savedMoneyIn).status() === 201);
  await page.waitForTimeout(800);

  // An expense paid from the same account.
  await page.goto(`${BASE}/expenses`, { waitUntil: "networkidle" });
  await page.click("#btn-new-expense");
  await page.getByLabel("Amount", { exact: true }).fill(String(EXPENSE.amount));
  await page.getByRole("button", { name: "Fuel & Electricity", exact: true }).first().click();
  await page.fill("#expense-description", EXPENSE.what);
  await page.getByRole("button", { name: /Paid from/ }).click();
  await page.getByRole("option", { name: new RegExp(ACCOUNT) }).click();
  const savedExpense = page.waitForResponse((r) => r.url().endsWith("/add") && r.request().method() === "POST");
  await page.click('button:has-text("Save expense")');
  check("expense is saved", (await savedExpense).status() === 201);
  await page.waitForTimeout(800);

  // The expense shows in the Expenses list.
  await page.goto(`${BASE}/expenses`, { waitUntil: "networkidle" });
  await page.getByText(EXPENSE.what).first().waitFor({ timeout: 10000 }).catch(() => {});
  check("expense shows in the Expenses list", (await page.getByText(EXPENSE.what).count()) > 0);

  // The expense shows on the Opay account statement.
  await page.goto(`${BASE}/money`, { waitUntil: "networkidle" });
  await page.getByRole("tab", { name: "Accounts", exact: true }).first().click();
  await page.getByRole("button", { name: new RegExp(ACCOUNT) }).first().click();
  await page.waitForSelector("#statement-title", { timeout: 10000 }).catch(() => {});
  await page.waitForTimeout(600);
  const statement = await page.locator("#statement-title").locator("xpath=ancestor::section[1]").textContent().catch(() => "");
  check("expense shows on the account statement", statement.includes(EXPENSE.what));

  // Cash at hand moves by money in minus the expense, and Home and Accounts match.
  const expected = (homeBefore ?? 0) + MONEY_IN - EXPENSE.amount;
  await page.goto(`${BASE}/dashboard`, { waitUntil: "networkidle" });
  const homeAfter = await cashAtHand(page);
  check("Cash at hand on Home moves by money in minus the expense", homeAfter === expected, `expected ${expected}, shown ${homeAfter}`);

  await page.goto(`${BASE}/money`, { waitUntil: "networkidle" });
  await page.getByRole("tab", { name: "Accounts", exact: true }).first().click();
  await page.waitForTimeout(600);
  const accountsAfter = await cashAtHand(page);
  check("Cash at hand on Money > Accounts matches Home", accountsAfter === homeAfter, `${accountsAfter} vs ${homeAfter}`);
} catch (err) {
  check("suite finished without an exception", false, err.message.split("\n")[0]);
} finally {
  await browser.close();
}
finish(pageErrors);
