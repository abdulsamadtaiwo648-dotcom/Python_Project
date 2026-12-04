/** Where a server message about a staff member belongs on the form. */
export type StaffField = "email" | "password" | "general";

export function staffFieldFor(message: string): StaffField {
  if (/email/i.test(message)) return "email";
  if (/password/i.test(message)) return "password";
  return "general";
}
