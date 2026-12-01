import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { buildReceiptHtml, lineTitle } from "./receipt";
import type { BusinessProfile, Sale } from "./types";

const profile = {
  company_name: "Ada Atelier",
  business_phone: "+2348012345678",
  business_address: "12 Market St, Yaba",
  logo_url: "/media/logo123",
} as BusinessProfile;

function sale(over: Partial<Sale> = {}): Sale {
  return {
    id: 1, description: "Ankara bag", total_value: 5000, amount_paid: 1000, balance_owed: 4000,
    customer_name: "Ada Okafor", payment_mode: "Cash", date: "2026-11-29 20:14", receipt_id: "REC-1",
    checkout_id: "c1", checkout_line_id: "l1", inventory_item_id: 1, quantity: 1, unit_price: 5000,
    sale_type: "unit", bundle_count: null, bundle_size: null, ...over,
  } as Sale;
}

const owing = { items: [sale()], total: 5000, paid: 1000, owed: 4000 };
const options = { branded: true, origin: "https://solobiz.dev" };

describe("receipt lines", () => {
  test("a unit line shows its quantity, unit price and amount under labelled columns", () => {
    const html = buildReceiptHtml({ items: [sale({ quantity: 3, unit_price: 1500, total_value: 4500 })], total: 4500, paid: 4500, owed: 0 }, profile, options);
    assert.match(html, /<th class="num">Qty<\/th><th class="num">Price<\/th><th class="num">Amount<\/th>/);
    assert.match(html, /<td class="item">Ankara bag<\/td>\s*<td class="num">3<\/td>\s*<td class="num">₦1,500<\/td>\s*<td class="num">₦4,500<\/td>/);
  });

  test("a bulk line names the bundle and has no single unit price", () => {
    const bulk = sale({ sale_type: "bulk", bundle_count: 2, bundle_size: 5, quantity: 10, unit_price: 0, total_value: 20000, description: "Jogger" });
    assert.equal(lineTitle(bulk), "2 bulk x Jogger (5 pcs each)");
    const html = buildReceiptHtml({ items: [bulk], total: 20000, paid: 20000, owed: 0 }, profile, options);
    assert.match(html, /<td class="num">2 bulk<\/td>\s*<td class="num">—<\/td>/);
  });

  test("the totals are the ones the server sent, not recalculated", () => {
    const html = buildReceiptHtml({ items: [sale()], total: 5000, paid: 1000, owed: 4000 }, profile, options);
    assert.match(html, /<span>Total<\/span><span>₦5,000<\/span>/);
    assert.match(html, /<span>Paid<\/span><span>₦1,000<\/span>/);
    assert.match(html, /<span>Balance due<\/span><span>₦4,000<\/span>/);
  });
});

describe("receipt footer", () => {
  test("a fully paid sale says so instead of showing a balance", () => {
    const html = buildReceiptHtml({ items: [sale({ amount_paid: 5000 })], total: 5000, paid: 5000, owed: 0 }, profile, options);
    assert.match(html, /PAID IN FULL/);
    assert.doesNotMatch(html, /Balance due/);
  });

  test("a branded receipt has the logo and no SoloBiz note; an unbranded one has the note", () => {
    const branded = buildReceiptHtml(owing, profile, options);
    assert.match(branded, /<img class="logo" src="https:\/\/solobiz\.dev\/media\/logo123"/);
    assert.doesNotMatch(branded, /Receipt made with SoloBiz/);

    const plain = buildReceiptHtml(owing, profile, { branded: false, origin: "https://solobiz.dev" });
    assert.doesNotMatch(plain, /<img class="logo"/);
    assert.match(plain, /Receipt made with SoloBiz/);
  });

  test("it always thanks the customer", () => {
    assert.match(buildReceiptHtml(owing, profile, options), /Thank you for your business!/);
  });
});

describe("receipt safety and missing details", () => {
  test("names and addresses from users are escaped", () => {
    const html = buildReceiptHtml({
      items: [sale({ customer_name: "<img src=x onerror=alert(1)>", description: "<b>Bag</b>" })],
      total: 5000, paid: 1000, owed: 4000,
    }, { ...profile, company_name: "<script>x</script>" } as BusinessProfile, options);
    assert.doesNotMatch(html, /<script>x<\/script>/);
    assert.doesNotMatch(html, /<img src=x/);
    assert.doesNotMatch(html, /<b>Bag<\/b>/);
    assert.match(html, /&lt;script&gt;x&lt;\/script&gt;/);
  });

  test("a sale with no customer name and no profile still prints", () => {
    const html = buildReceiptHtml({ items: [sale({ customer_name: "", payment_mode: "" })], total: 5000, paid: 5000, owed: 0 }, null, options);
    assert.match(html, /Walk-in customer/);
    assert.match(html, /class="shop">SoloBiz</);
    assert.match(html, /Payment method<\/dt><dd>Cash</);
  });
});

describe("receipt identity and transaction details", () => {
  test("the RC number and business ID print under the address when they are set", () => {
    const html = buildReceiptHtml(owing, { ...profile, rc_number: "RC 1234567", business_id: "SB-7KQ2M9XD" } as BusinessProfile, options);
    assert.match(html, /<p class="muted">RC 1234567<\/p>/);
    assert.match(buildReceiptHtml(owing, { ...profile, rc_number: "1234567" } as BusinessProfile, options), /<p class="muted">RC No\. 1234567<\/p>/);
    assert.match(html, /<p class="muted">Business ID: SB-7KQ2M9XD<\/p>/);
  });

  test("they are left off the receipt when they are not set", () => {
    const html = buildReceiptHtml(owing, { ...profile, rc_number: "", business_id: undefined } as BusinessProfile, options);
    assert.doesNotMatch(html, /RC No\./);
    assert.doesNotMatch(html, /Business ID/);
  });

  test("the transaction details give the payment method, item count and transaction reference", () => {
    const html = buildReceiptHtml({ items: [sale({ checkout_id: "CHK-42" }), sale({ id: 2, checkout_id: "CHK-42" })], total: 10000, paid: 10000, owed: 0 }, profile, options);
    assert.match(html, /Transaction details/);
    assert.match(html, /<dt>Payment method<\/dt><dd>Cash<\/dd>/);
    assert.match(html, /<dt>Items<\/dt><dd>2<\/dd>/);
    assert.match(html, /<dt>Transaction ref<\/dt><dd class="ref">CHK-42<\/dd>/);
  });

  test("a sale without a transaction reference leaves that line off", () => {
    const html = buildReceiptHtml({ items: [sale({ checkout_id: null })], total: 5000, paid: 5000, owed: 0 }, profile, options);
    assert.doesNotMatch(html, /Transaction ref/);
  });
});

describe("receipt proof of authenticity", () => {
  test("a receipt with a proof shows the code and where to verify it", () => {
    const html = buildReceiptHtml(owing, profile, { ...options, proof: { code: "3F9A-0C1B-7E2D-44AB", verifyPath: "/verify/SB-7KQ2M9XD/REC-1" } });
    assert.match(html, /Proof of authenticity/);
    assert.match(html, /<p class="proof-code">3F9A-0C1B-7E2D-44AB<\/p>/);
    assert.match(html, /<p class="verify-url">https:\/\/solobiz\.dev\/verify\/SB-7KQ2M9XD\/REC-1<\/p>/);
    assert.doesNotMatch(html, /Not yet verified/);
  });

  test("a receipt without a proof says it is not yet verified", () => {
    const html = buildReceiptHtml(owing, profile, { ...options, proof: null });
    assert.match(html, /Not yet verified/);
    assert.doesNotMatch(html, /<p class="proof-code">/);
  });
});
