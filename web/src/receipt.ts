import type { BusinessProfile, Sale } from "./types";
import { escapeHtml } from "./escape";
import { dateTimeLabel, money } from "./format";

/** The sale lines and totals a receipt is printed from. Totals come from the server; nothing is recalculated here. */
export interface ReceiptData {
  items: Sale[];
  total: number;
  paid: number;
  owed: number;
}

export interface ReceiptOptions {
  /** Business logo and no "made with SoloBiz" note: the owner's plan includes branding. */
  branded: boolean;
  /** Where the logo is served from, and where the verify link points, e.g. window.location.origin. */
  origin: string;
  /** SoloBiz's signed proof for this receipt, or null when it could not be issued (for example, the sale is not synced yet). */
  proof?: { code: string; verifyPath: string } | null;
}

/** The item name as the receipt shows it. Bulk lines name the bundle. */
export function lineTitle(s: Sale): string {
  if (s.sale_type === "bulk" && s.bundle_count) {
    const size = s.bundle_size || Math.round(s.quantity / s.bundle_count);
    return `${s.bundle_count} bulk x ${s.description} (${size} pcs each)`;
  }
  return s.description;
}

/** The quantity column: pieces for a unit line, bundles for a bulk line. */
function quantityLabel(s: Sale): string {
  if (s.sale_type === "bulk" && s.bundle_count) return `${s.bundle_count} bulk`;
  return String(s.quantity);
}

/** The price column: the unit price. A bulk line has no single unit price, so it shows a dash. */
function priceLabel(s: Sale): string {
  return s.sale_type === "bulk" ? "—" : money(s.unit_price);
}

const STYLE = `
  @page { size: 80mm auto; margin: 5mm; }
  * { box-sizing: border-box; }
  body { font: 13px/1.4 Inter, system-ui, -apple-system, sans-serif; color: #0f172a; margin: 0; padding: 16px; }
  .receipt { width: 72mm; max-width: 100%; margin: 0 auto; }
  .center { text-align: center; }
  .logo { height: 44px; margin-bottom: 6px; }
  .shop { font-size: 16px; font-weight: 700; margin: 0; }
  .muted { color: #475569; margin: 2px 0; }
  .title { font-size: 14px; font-weight: 700; letter-spacing: 0.12em; margin: 12px 0 6px; }
  .rule { border: 0; border-top: 1px dashed #94a3b8; margin: 10px 0; }
  .meta { display: grid; grid-template-columns: auto 1fr; gap: 2px 8px; margin: 0; }
  .meta dt { color: #475569; }
  .meta dd { margin: 0; text-align: right; }
  .meta dd.ref { word-break: break-all; font-size: 11px; }
  .section { font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #475569; margin: 0 0 6px; }
  table { width: 100%; border-collapse: collapse; }
  th { text-align: left; font-size: 11px; font-weight: 600; color: #475569; text-transform: uppercase; padding: 0 0 4px; }
  th.num, td.num { text-align: right; }
  td { vertical-align: top; padding: 4px 0; }
  td.item { padding-right: 6px; word-break: break-word; }
  .totals { margin-top: 4px; }
  .totals div { display: flex; justify-content: space-between; padding: 2px 0; }
  .totals .grand { font-size: 15px; font-weight: 700; border-top: 1px solid #0f172a; margin-top: 4px; padding-top: 4px; }
  .due { font-weight: 700; }
  .paid-in-full { font-weight: 700; letter-spacing: 0.08em; margin: 8px 0 0; }
  .thanks { margin: 12px 0 0; font-weight: 600; }
  .powered { margin-top: 10px; font-size: 11px; color: #94a3b8; }
  .proof { margin-top: 4px; }
  .proof-code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 15px; font-weight: 700; letter-spacing: 0.06em; margin: 2px 0 8px; }
  .verify-url { font-size: 11px; word-break: break-all; margin: 2px 0 0; }
  .unverified { font-size: 11px; color: #92400e; margin-top: 4px; }
`;

/**
 * A normal shop receipt: business header, receipt number, date and customer, the lines with
 * quantity, unit price and amount, the totals, and what is still owed. Everything that came from
 * a user or the server is escaped before it goes into the HTML.
 */
export function buildReceiptHtml(r: ReceiptData, profile: BusinessProfile | null, options: ReceiptOptions): string {
  const first = r.items[0];
  const esc = escapeHtml;
  const logo = options.branded && profile?.logo_url
    ? `<img class="logo" src="${esc(options.origin + profile.logo_url)}" alt="">`
    : "";
  const phone = profile?.business_phone ? `<p class="muted">${esc(profile.business_phone)}</p>` : "";
  const address = profile?.business_address ? `<p class="muted">${esc(profile.business_address)}</p>` : "";
  // "RC 1234567" is shown as typed; a bare "1234567" gets the "RC No." label.
  const rcText = (profile?.rc_number || "").trim();
  const rcLabel = /^rc\b/i.test(rcText) ? rcText : `RC No. ${rcText}`;
  const rcNumber = rcText ? `<p class="muted">${esc(rcLabel)}</p>` : "";
  const businessId = profile?.business_id ? `<p class="muted">Business ID: ${esc(profile.business_id)}</p>` : "";
  const paymentMode = first.payment_mode || "Cash";
  const reference = first.checkout_id
    ? `<dt>Transaction ref</dt><dd class="ref">${esc(first.checkout_id)}</dd>`
    : "";
  const rows = r.items.map((s) => `
      <tr>
        <td class="item">${esc(lineTitle(s))}</td>
        <td class="num">${esc(quantityLabel(s))}</td>
        <td class="num">${esc(priceLabel(s))}</td>
        <td class="num">${esc(money(s.total_value))}</td>
      </tr>`).join("");
  const balance = r.owed > 0
    ? `<div class="due"><span>Balance due</span><span>${esc(money(r.owed))}</span></div>`
    : `<p class="paid-in-full center">PAID IN FULL</p>`;
  const proof = options.proof
    ? `<div class="proof center">
    <p class="section">Proof of authenticity</p>
    <p class="proof-code">${esc(options.proof.code)}</p>
    <p class="muted">Verify this receipt at</p>
    <p class="verify-url">${esc(options.origin + options.proof.verifyPath)}</p>
  </div>`
    : `<p class="unverified center">Not yet verified. Print this receipt again once you are online to add the proof code.</p>`;
  const powered = options.branded ? "" : `<p class="powered center">Receipt made with SoloBiz</p>`;

  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Receipt ${esc(first.receipt_id)}</title>
<style>${STYLE}</style>
</head>
<body>
<div class="receipt">
  <header class="center">
    ${logo}
    <p class="shop">${esc(profile?.company_name || "SoloBiz")}</p>
    ${address}
    ${phone}
    ${rcNumber}
    ${businessId}
    <p class="title">RECEIPT</p>
  </header>
  <hr class="rule">
  <dl class="meta">
    <dt>Receipt no.</dt><dd>${esc(first.receipt_id)}</dd>
    <dt>Date</dt><dd>${esc(dateTimeLabel(first.date))}</dd>
    <dt>Customer</dt><dd>${esc(first.customer_name || "Walk-in customer")}</dd>
  </dl>
  <hr class="rule">
  <p class="section">Transaction details</p>
  <dl class="meta">
    <dt>Payment method</dt><dd>${esc(paymentMode)}</dd>
    <dt>Items</dt><dd>${r.items.length}</dd>
    ${reference}
  </dl>
  <hr class="rule">
  <table>
    <thead><tr><th>Item</th><th class="num">Qty</th><th class="num">Price</th><th class="num">Amount</th></tr></thead>
    <tbody>${rows}
    </tbody>
  </table>
  <hr class="rule">
  <div class="totals">
    <div class="grand"><span>Total</span><span>${esc(money(r.total))}</span></div>
    <div><span>Paid</span><span>${esc(money(r.paid))}</span></div>
    ${balance}
  </div>
  <hr class="rule">
  <p class="thanks center">Thank you for your business!</p>
  <hr class="rule">
  ${proof}
  ${powered}
</div>
</body>
</html>`;
}
