"use client";

import { useParams, useRouter } from "next/navigation";
import EmployeeGalleryDialog from "@/components/EmployeeGalleryDialog";

/** Phone subpage for the camera gallery the desktop opens as a dialog. */
export default function EmployeeGalleryPage() {
  const params = useParams<{ name: string }>();
  const router = useRouter();
  const name = decodeURIComponent(params.name || "");

  return (
    <EmployeeGalleryDialog
      open
      name={name}
      onClose={() => router.push("/employees")}
      onChanged={() => {}}
    />
  );
}
