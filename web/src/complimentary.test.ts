import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { complimentaryText } from "./complimentary";

const base = { plan_name: "Pro", plan: "pro" };

describe("complimentary Pro wording", () => {
  test("shows Pro (complimentary) until the end date, with no payment needed", () => {
    const text = complimentaryText({ ...base, complimentary: true, complimentary_until: "2027-03-07T22:59:59.000Z", complimentary_days_left: 60 });
    assert.ok(text);
    assert.equal(text.title, "Pro (complimentary)");
    assert.match(text.line, /Active until 7 Mar 2027\. No payment is needed before then\./);
    assert.equal(text.reminder, null);
  });

  test("reminds the business in the last seven days", () => {
    const text = complimentaryText({ ...base, complimentary: true, complimentary_until: "2027-03-07T22:59:59.000Z", complimentary_days_left: 5, complimentary_reminder: true });
    assert.match(text!.reminder!, /ends in 5 days\. Choose a plan before 7 Mar 2027 to keep Pro\./);
  });

  test("a single day left is said in the singular", () => {
    const text = complimentaryText({ ...base, complimentary: true, complimentary_until: "2027-03-07T22:59:59.000Z", complimentary_days_left: 1, complimentary_reminder: true });
    assert.match(text!.reminder!, /ends in 1 day\./);
  });

  test("nothing is shown for a business without a grant", () => {
    assert.equal(complimentaryText({ ...base, complimentary: false }), null);
    assert.equal(complimentaryText({ ...base }), null);
  });
});
