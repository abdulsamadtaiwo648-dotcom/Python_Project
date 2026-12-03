// Website builder checks at 390px. A business with no website sees the numbered setup steps;
// a business with a website sees the summary card instead.
//
//   BASE_URL=... OWNER_EMAIL=... OWNER_PASSWORD=... \
//   FRESH_OWNER_EMAIL=... FRESH_OWNER_PASSWORD=... node e2e/website.e2e.mjs
//
// OWNER has a published website. FRESH_OWNER has never set one up (its website step is
// skipped when those variables are not set).

import { BASE, owner, makeRun, openPhone, signIn } from "./lib.mjs";

const { check, skip, finish } = makeRun("website");
const { browser, context, page, pageErrors } = await openPhone();
try {
  // A business with a published website: the summary card, not the setup steps.
  check("website owner signs in", await signIn(page, owner()));
  await page.goto(`${BASE}/website`, { waitUntil: "networkidle" });
  await page.locator(".wb-summary, #step-layout").first().waitFor({ timeout: 15000 }).catch(() => {});
  check("summary card shows when a website exists", (await page.locator(".wb-summary").count()) === 1);
  check("setup steps are hidden when a website exists", (await page.locator("#step-layout").count()) === 0);

  // A business with no website yet: the numbered setup steps.
  const fresh = process.env.FRESH_OWNER_EMAIL;
  const freshPassword = process.env.FRESH_OWNER_PASSWORD;
  if (!fresh || !freshPassword) {
    skip("setup steps for a business with no website", "set FRESH_OWNER_EMAIL and FRESH_OWNER_PASSWORD");
  } else {
    await context.clearCookies();
    check("fresh owner signs in", await signIn(page, { email: fresh, password: freshPassword }));
    await page.goto(`${BASE}/website`, { waitUntil: "networkidle" });
    await page.locator("#step-layout").waitFor({ timeout: 15000 }).catch(() => {});
    const layoutTitle = (await page.locator("#step-layout").textContent().catch(() => "")) || "";
    check("step 1 is choosing a layout", layoutTitle.includes("Choose a layout"), layoutTitle.trim());
    check("step 2 is business details", (await page.locator("#step-details").count()) === 1);
    check("step 3 is the products or services", (await page.locator("#step-content").count()) === 1);
    check("no summary card before a website exists", (await page.locator(".wb-summary").count()) === 0);
  }
} catch (err) {
  check("suite finished without an exception", false, err.message.split("\n")[0]);
} finally {
  await browser.close();
}
finish(pageErrors);
