/**
 * Lifter (forklift) type labels for the lifter registry, see CLAUDE.md
 * "Lifter zone authorization". Same pattern as vehicleTypes.ts/designations.ts:
 * a starting vocabulary, with "Other" always opening a free-text field so an
 * admin can register a type not covered here without being blocked by this
 * list.
 */
export const LIFTER_TYPE_OPTIONS = [
  "Forklift",
  "Reach Truck",
  "Pallet Jack",
  "Order Picker",
  "Other",
] as const;

export const OTHER_LIFTER_TYPE = "Other";

export const LIFTER_STATUS_OPTIONS = ["active", "inactive"] as const;
export type LifterStatus = (typeof LIFTER_STATUS_OPTIONS)[number];

export function formatLifterStatus(status: string | null | undefined): string {
  return status === "inactive" ? "Inactive" : "Active";
}
