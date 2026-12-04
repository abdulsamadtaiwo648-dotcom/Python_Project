/** The reminder times the owner can choose, in Lagos time: 6 PM to 9 PM. */
export const REMINDER_HOURS = [18, 19, 20, 21] as const;

/** "8 PM" for 20. */
export function reminderTimeLabel(hour: number): string {
  const h12 = ((hour + 11) % 12) + 1;
  return `${h12} ${hour < 12 ? "AM" : "PM"}`;
}
