import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { initialCashAtHand, sumClosingBalances } from "./cashAtHand";
import type { AccountView } from "./types";

const account = (over: Partial<AccountView> = {}): AccountView => ({
  id: 1, name: "Opay", is_default: true, archived: false, opening_balance: "0", opening_date: "2026-01-01", ...over,
});

describe("cash at hand before the balances are known", () => {
  test("while the accounts are loading it is unknown, never 0", () => {
    assert.equal(initialCashAtHand([], true), undefined);
    assert.equal(initialCashAtHand([account()], true), undefined);
  });

  test("once loaded with no accounts at all, it is 0", () => {
    assert.equal(initialCashAtHand([], false), 0);
  });

  test("once loaded with an active account, the balance is still on its way", () => {
    assert.equal(initialCashAtHand([account()], false), undefined);
  });

  test("archived accounts do not count as active", () => {
    assert.equal(initialCashAtHand([account({ archived: true })], false), 0);
  });
});

describe("cash at hand total", () => {
  test("adds the account balances in kobo, so the sum has no float drift", () => {
    assert.equal(sumClosingBalances(["1000.10", "2000.20", "-300.30"]), 2700);
    assert.equal(sumClosingBalances(["0.10", "0.20"]), 0.3);
  });

  test("an overdrawn total is negative", () => {
    assert.equal(sumClosingBalances(["-500", "100"]), -400);
  });
});

import { trendAnchors } from "./cashAtHand";

describe("account card trend", () => {
  test("the last point is today, so the card's balance matches Cash at hand", () => {
    const anchors = trendAnchors("2026-12-02");
    assert.equal(anchors.length, 6);
    assert.equal(anchors[5], "2026-12-02");
    assert.equal(anchors[0], "2026-07-15");
  });
});
