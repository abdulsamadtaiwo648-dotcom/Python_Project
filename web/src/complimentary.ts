import { dateLabel } from "./format";

/** Every date in SoloBiz is in Lagos time, wherever the viewer is. */
const LAGOS = { day: "numeric", month: "short", year: "numeric", timeZone: "Africa/Lagos" } as const;

/** The words a business sees about a complimentary Pro grant, or null when it has none. */
export interface ComplimentaryText {
  /** Shown as the plan name, e.g. "Pro (complimentary)". */
  title: string;
  /** Until when, with no payment needed before then. */
  line: string;
  /** Set in the last week before the end: a reminder to choose a plan. */
  reminder: string | null;
}

export function complimentaryText(current: {
  complimentary?: boolean;
  complimentary_until?: string | null;
  complimentary_days_left?: number | null;
  complimentary_reminder?: boolean;
  plan_name: string;
}): ComplimentaryText | null {
  if (!current.complimentary || !current.complimentary_until) return null;
  const until = dateLabel(current.complimentary_until, LAGOS);
  const days = current.complimentary_days_left ?? 0;
  return {
    title: `${current.plan_name} (complimentary)`,
    line: `Active until ${until}. No payment is needed before then.`,
    reminder: current.complimentary_reminder
      ? `Your complimentary Pro ends in ${days} day${days === 1 ? "" : "s"}. Choose a plan before ${until} to keep Pro.`
      : null,
  };
}
