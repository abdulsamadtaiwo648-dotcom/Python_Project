// Staff checks at 390px. The owner adds a staff member with the Sales role. That person
// signs in and sees only the pages the role allows.
//
//   BASE_URL=... OWNER_EMAIL=... OWNER_PASSWORD=... node e2e/staff.e2e.mjs
//
// The staff account is created on each run with a unique email, so it can be run again.

import { BASE, owner, makeRun, openPhone, signIn } from "./lib.mjs";

const { check, finish } = makeRun("staff");
const stamp = Date.now();
const STAFF = { name: `E2E Sales ${stamp}`, email: `e2e.staff.${stamp}@example.com`, password: "Staff1234" };

// Pages the Sales role may use, and pages it may not.
const ALLOWED_HREFS = ["/sales"];
const DENIED_HREFS = ["/team", "/budget", "/plans", "/inventory", "/reports", "/expenses", "/website", "/accounts"];

const ownerRun = await openPhone();
const staffRun = await openPhone();
try {
  // ---- owner adds the staff member ---------------------------------------------
  check("owner signs in", await signIn(ownerRun.page, owner()));
  await ownerRun.page.goto(`${BASE}/team`, { waitUntil: "networkidle" });
  await ownerRun.page.getByRole("button", { name: "+ Add staff" }).click();
  await ownerRun.page.fill("#staff-name", STAFF.name);
  await ownerRun.page.fill("#staff-email", STAFF.email);
  await ownerRun.page.fill("#staff-password", STAFF.password);
  await ownerRun.page.locator('input[name="role"][value="sales"]').check({ force: true });
  const saved = ownerRun.page.waitForResponse((r) => /\/api\/staff/.test(r.url()) && r.request().method() === "POST", { timeout: 15000 }).catch(() => null);
  await ownerRun.page.locator("#staff-name").locator("xpath=ancestor::form").locator("button[type=submit]").click();
  const response = await saved;
  check("owner saves the staff member", response !== null && response.status() < 300, response ? String(response.status()) : "no response");
  await ownerRun.page.waitForTimeout(800);
  const listed = (await ownerRun.page.textContent("body")).includes(STAFF.name);
  check("the new staff member is listed on Team", listed);

  // ---- staff member signs in on a phone ----------------------------------------
  check("staff member signs in", await signIn(staffRun.page, { email: STAFF.email, password: STAFF.password }));

  // The links the staff member can see, in the navigation and in the More menu.
  await staffRun.page.waitForTimeout(500);
  const moreButton = staffRun.page.getByRole("button", { name: /^More$/ }).first();
  if (await moreButton.count()) await moreButton.click().catch(() => {});
  await staffRun.page.waitForTimeout(300);
  const hrefs = await staffRun.page.$$eval('a[href^="/"]', (links) => [...new Set(links.map((a) => a.getAttribute("href")))]);
  console.log("visible links for the Sales role:", hrefs.join(" "));
  for (const href of ALLOWED_HREFS) {
    check(`the Sales role can open ${href}`, hrefs.includes(href));
  }
  for (const href of DENIED_HREFS) {
    check(`the Sales role has no link to ${href}`, !hrefs.includes(href));
  }

  // Typing a page's address directly does not open it either.
  for (const href of ["/team", "/budget", "/expenses"]) {
    await staffRun.page.goto(`${BASE}${href}`, { waitUntil: "networkidle" });
    await staffRun.page.waitForTimeout(500);
    const text = (await staffRun.page.textContent("body")) || "";
    const url = staffRun.page.url();
    const opened = url.endsWith(href);
    check(`typing ${href} does not open it for the Sales role`, !opened || /not allowed|don't have access|not available|ask the owner/i.test(text), url);
  }

  // The permitted page still works.
  await staffRun.page.goto(`${BASE}/sales`, { waitUntil: "networkidle" });
  check("Sales still opens for the Sales role", (await staffRun.page.textContent("body")).includes("Sales"));
} catch (err) {
  check("suite finished without an exception", false, err.message.split("\n")[0]);
} finally {
  await ownerRun.browser.close();
  await staffRun.browser.close();
}
finish([...ownerRun.pageErrors, ...staffRun.pageErrors]);
