// Offline outbox. Changes made without a connection are kept on this device,
// shown straight away, and sent to the server later, in order. Each carries an
// id the server remembers, so a send that landed but was never confirmed is not
// applied twice.

import type { Expense, Sale } from "./types";

export type OpKind = "checkout" | "expense_add" | "expense_edit" | "expense_delete" | "payment" | "sale_delete";

export interface Op {
  id: string;
  kind: OpKind;
  method: "POST" | "PUT" | "DELETE";
  url: string;
  body?: unknown;
  at: number;
  /** What the screen should look like until the server confirms it. */
  meta: {
    sales?: Sale[];                      // checkout: rows to show
    stock?: Record<number, number>;      // product id -> units (checkout takes, sale_delete returns)
    expense?: Expense;                   // expense_add
    expenseId?: number;                  // expense_edit / expense_delete
    patch?: Partial<Expense>;            // expense_edit
    saleId?: number;                     // payment
    amount?: number;                     // payment
    checkoutId?: string | null;          // sale_delete
    saleIds?: number[];                  // sale_delete
  };
}

export interface FailedOp { id: string; kind: OpKind; message: string }

const key = (userId: string, what: "outbox" | "failed") => `solobiz:${what}:${userId}`;

function read<T>(k: string): T[] {
  try {
    return JSON.parse(localStorage.getItem(k) || "[]") as T[];
  } catch {
    return [];
  }
}
function write<T>(k: string, items: T[]) {
  try {
    localStorage.setItem(k, JSON.stringify(items));
  } catch {
    /* storage full or blocked: the queue still works for this visit */
  }
}

export const newOpId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `op-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// The queue is written to two places on every change: localStorage (read
// instantly at start-up) and IndexedDB (a second copy that survives if one of
// them is lost). Both live through restarts and power-off; only the user wiping
// the site's data removes them, so we also ask the browser not to evict them.
const IDB_NAME = "solobiz-outbox";

function idb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open(IDB_NAME, 1);
    open.onupgradeneeded = () => open.result.createObjectStore("queues");
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}

async function idbPut(k: string, value: unknown) {
  try {
    const db = await idb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("queues", "readwrite");
      tx.objectStore("queues").put(value, k);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch {
    /* IndexedDB unavailable: localStorage still holds the queue */
  }
}

async function idbGet<T>(k: string): Promise<T[]> {
  try {
    const db = await idb();
    const result = await new Promise<T[]>((resolve, reject) => {
      const req = db.transaction("queues").objectStore("queues").get(k);
      req.onsuccess = () => resolve((req.result as T[]) ?? []);
      req.onerror = () => reject(req.error);
    });
    db.close();
    return result;
  } catch {
    return [];
  }
}

/** Ask the browser to keep this site's data even when the device is short on space. */
export async function requestDurableStorage(): Promise<boolean> {
  try {
    return (await navigator.storage?.persist?.()) ?? false;
  } catch {
    return false;
  }
}

export const loadOutbox = (userId: string) => read<Op>(key(userId, "outbox"));
export const saveOutbox = (userId: string, ops: Op[]) => {
  write(key(userId, "outbox"), ops);
  void idbPut(key(userId, "outbox"), ops);
};
/** Changes found only in the IndexedDB copy (e.g. localStorage was cleared). */
export async function recoverOutbox(userId: string, current: Op[]): Promise<Op[]> {
  const mirror = await idbGet<Op>(key(userId, "outbox"));
  const have = new Set(current.map((o) => o.id));
  return mirror.filter((o) => !have.has(o.id));
}
export const loadFailed = (userId: string) => read<FailedOp>(key(userId, "failed"));
export const saveFailed = (userId: string, items: FailedOp[]) => write(key(userId, "failed"), items);

let tempId = -Date.now();
/** Ids below zero mark rows that exist only on this device so far. */
export const nextTempId = () => (tempId -= 1);

// Africa/Lagos is UTC+1 all year (no daylight saving), so a fixed offset gives the business clock.
// Read it with the getUTC* methods: the shifted Date holds Lagos wall-clock time.
const LAGOS_OFFSET_MS = 60 * 60 * 1000;
const lagosWallClock = (d: Date) => new Date(d.getTime() + LAGOS_OFFSET_MS);

/** The business day (Lagos) as YYYY-MM-DD, the value a date input uses. Matches the server's day. */
export function todayIso(d = new Date()): string {
  const w = lagosWallClock(d);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${w.getUTCFullYear()}-${p(w.getUTCMonth() + 1)}-${p(w.getUTCDate())}`;
}

/** The oldest day the server accepts: two years back. */
export function minEntryIso(d = new Date()): string {
  return todayIso(new Date(d.getTime() - 730 * 24 * 60 * 60 * 1000));
}

/** The stored display form on a chosen business day, e.g. "2026-11-25 09:41 AM". */
export function dayStamp(day: string, d = new Date()): string {
  return `${day} ${nowStamp(d).slice(11)}`;
}

/** "YYYY-MM-DD hh:mm AM" on the Lagos clock: the same stamp the server stores for a sale or expense. */
export function nowStamp(d = new Date()): string {
  const w = lagosWallClock(d);
  const h = w.getUTCHours() % 12 || 12;
  const p = (n: number) => String(n).padStart(2, "0");
  return `${w.getUTCFullYear()}-${p(w.getUTCMonth() + 1)}-${p(w.getUTCDate())} ${p(h)}:${p(w.getUTCMinutes())} ${w.getUTCHours() >= 12 ? "PM" : "AM"}`;
}

/**
 * Remove one account's offline data from this device: queued changes, failed changes and
 * budget limits. Other accounts that used this device are left alone.
 */
export async function clearDeviceData(userId: string): Promise<void> {
  try {
    localStorage.removeItem(key(userId, "outbox"));
    localStorage.removeItem(key(userId, "failed"));
    localStorage.removeItem(`solobiz:budgets:${userId}`);
  } catch {
    /* storage blocked: nothing stored here to remove */
  }
  try {
    const db = await idb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction("queues", "readwrite");
      tx.objectStore("queues").delete(key(userId, "outbox"));
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch {
    /* IndexedDB unavailable: the localStorage copy above was the only one */
  }
}

/** The warning shown before signing out when changes are still waiting to be sent. */
export function signOutWarning(pending: number): string {
  return `${pending} change${pending === 1 ? " is" : "s are"} on this device and not sent yet. ` +
    `If you sign out now, ${pending === 1 ? "it is" : "they are"} deleted from this device and will not be saved. Sign out and delete?`;
}
