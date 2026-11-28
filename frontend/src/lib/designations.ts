/**
 * Role / designation labels for enrolled people. This system enrolls more
 * than just students (teachers, supervisors, guards, visitors, ...), so the
 * list is a starting point, "Other" always opens a free-text field so an
 * admin can enter any designation not covered here.
 *
 * Shared by the enrollment wizard (assigns a designation) and the Access
 * Logs / Clips filters (filter by designation) so the vocabulary stays
 * consistent across the app.
 */
export const DESIGNATION_OPTIONS = [
  "Student",
  "Teacher",
  "Supervisor",
  "Guard",
  "Staff",
  "Manager",
  "Visitor",
  "Contractor",
] as const;

export const OTHER_DESIGNATION = "Other";

/** Human label for a stored designation (falls back to the raw string). */
export function formatDesignation(designation: string | null | undefined): string {
  return (designation ?? "").trim();
}
