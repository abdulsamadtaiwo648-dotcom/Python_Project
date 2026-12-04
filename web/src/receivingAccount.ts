import type { AccountView } from "./types";

/** The active accounts a payment can be received into, and the default one it goes to unless the owner
 * picks another. */
export function receivingChoices(accounts: AccountView[]) {
  const active = accounts.filter((a) => !a.archived);
  const fallback = active.find((a) => a.is_default) ?? active[0] ?? null;
  return { active, fallback };
}

/** The account id to send with a payment. Only sent when the business has two or more active accounts;
 * otherwise undefined, and the server uses the default account. */
export function receivingAccountToSend(accounts: AccountView[], chosen: number | null): number | undefined {
  const { active, fallback } = receivingChoices(accounts);
  if (active.length < 2) return undefined;
  return chosen ?? fallback?.id ?? undefined;
}
