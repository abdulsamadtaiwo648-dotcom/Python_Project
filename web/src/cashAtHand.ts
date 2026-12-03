import { useEffect, useState } from "react";
import { api } from "./api";
import { todayIso } from "./offline";
import type { AccountView } from "./types";

/** Cash at hand: the balance of every active account, added together, as of today. Read from the
 * account statements, which already count each movement once. Home and Money both use this hook,
 * so they always show the same figure.
 *
 * undefined = not known yet (show a skeleton, never 0), null = the balances could not be loaded.
 */

/** What to show before any balance has been read: unknown while the accounts load or while the
 * balances are on their way; 0 only when the accounts have loaded and there is no active account. */
export function initialCashAtHand(accounts: AccountView[], loading: boolean): number | undefined {
  if (loading) return undefined;
  return accounts.some((a) => !a.archived) ? undefined : 0;
}

/** Adds the account balances in kobo, so the total has no floating-point drift. */
export function sumClosingBalances(balances: string[]): number {
  return balances.reduce((sum, b) => sum + Math.round(Number(b) * 100), 0) / 100;
}

export function useCashAtHand(accounts: AccountView[], stamp: unknown, loading: boolean): number | null | undefined {
  const [value, setValue] = useState<number | null | undefined>(() => initialCashAtHand(accounts, loading));
  useEffect(() => {
    if (loading) { setValue(undefined); return; }
    const active = accounts.filter((a) => !a.archived);
    if (active.length === 0) { setValue(0); return; }
    let live = true;
    const anchor = todayIso();
    Promise.all(active.map((a) =>
      api.get<{ closing: { balance: string } }>(`/api/accounts/${a.id}/statement?period=month&date=${anchor}`)))
      .then((results) => {
        if (live) setValue(sumClosingBalances(results.map((r) => r.closing.balance)));
      })
      .catch(() => { if (live) setValue(null); });
    return () => { live = false; };
  }, [accounts, stamp, loading]);
  return value;
}

/** The six month-end dates a card's trend is read at, oldest first. The last one is today, so the
 * card's current balance is read on the same day as the Cash at hand total. */
export function trendAnchors(today: string = todayIso()): string[] {
  const [y, m] = today.split("-").map(Number);
  return Array.from({ length: 6 }, (_, i) => {
    if (i === 5) return today;
    const d = new Date(Date.UTC(y, m - 1 - (5 - i), 15));
    return d.toISOString().slice(0, 10);
  });
}
