import { redirect } from "next/navigation";

/** Door list removed. ZKTeco opens its own doors. Camera relays live on Hardware. */
export default function HrmDoorsPage() {
  redirect("/hrm/devices");
}
