/**
 * Vehicle type labels for the registered-vehicle roster (ANPR gate
 * authorization, see CLAUDE.md "Vehicle authorization"). Same pattern as
 * designations.ts for employees: a starting vocabulary, with "Other" always
 * opening a free-text field so an admin can register a type not covered here
 * (a forklift, a delivery cart, ...) without being blocked by this list.
 */
export const VEHICLE_TYPE_OPTIONS = [
  "Car",
  "Motorcycle",
  "Van",
  "Truck",
  "Bus",
  "Rickshaw",
  "Other",
] as const;

export const OTHER_VEHICLE_TYPE = "Other";

export const VEHICLE_STATUS_OPTIONS = ["active", "inactive"] as const;
export type VehicleStatus = (typeof VEHICLE_STATUS_OPTIONS)[number];

export function formatVehicleStatus(status: string | null | undefined): string {
  return status === "inactive" ? "Inactive" : "Active";
}
