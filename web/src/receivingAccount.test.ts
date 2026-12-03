import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { receivingAccountToSend, receivingChoices } from "./receivingAccount";
import type { AccountView } from "./types";

const acc = (over: Partial<AccountView>): AccountView => ({
  id: 1, name: "Cash", is_default: false, archived: false, opening_balance: "0", opening_date: "2026-01-01", ...over,
});

describe("Received into", () => {
  test("the default account is the one used when the owner chooses nothing", () => {
    const accounts = [acc({ id: 1, name: "Petty cash" }), acc({ id: 2, name: "Opay", is_default: true })];
    assert.equal(receivingChoices(accounts).fallback?.id, 2);
    assert.equal(receivingAccountToSend(accounts, null), 2);
  });

  test("the owner's choice is sent when there are two or more accounts", () => {
    const accounts = [acc({ id: 1, is_default: true }), acc({ id: 2, name: "Opay" })];
    assert.equal(receivingAccountToSend(accounts, 2), 2);
  });

  test("with one account nothing is sent, and the server uses the default", () => {
    assert.equal(receivingAccountToSend([acc({ id: 1, is_default: true })], null), undefined);
  });

  test("archived accounts are not offered", () => {
    const accounts = [acc({ id: 1, is_default: true }), acc({ id: 2, archived: true }), acc({ id: 3 })];
    assert.deepEqual(receivingChoices(accounts).active.map((a) => a.id), [1, 3]);
  });

  test("nothing is sent while the accounts are still loading", () => {
    assert.equal(receivingAccountToSend([], null), undefined);
  });
});
