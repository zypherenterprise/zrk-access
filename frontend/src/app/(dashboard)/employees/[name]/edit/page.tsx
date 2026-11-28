"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { PersonEditDialog } from "@/components/PersonEditDialog";
import { API_BASE as API } from "@/lib/api";
import { ZrkLoader } from "@/components/ui/zrk-loader";

interface FaceRow {
  name: string;
  zones: { id: number; name: string; description: string }[];
  designation: string;
  employee_code?: string;
  has_device_pin?: boolean;
  hrm_status?: string;
  fingerprint_enrolled?: boolean;
  zk_face_enrolled?: boolean;
}

/** Phone subpage for the same editor the desktop opens as a dialog. */
export default function EmployeeEditPage() {
  const params = useParams<{ name: string }>();
  const router = useRouter();
  const name = decodeURIComponent(params.name || "");
  const [face, setFace] = useState<FaceRow | null>(null);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    let alive = true;
    fetch(`${API}/api/faces`, { credentials: "include" })
      .then((r) => r.ok ? r.json() : { faces: [] })
      .then((d) => {
        if (!alive) return;
        const row = (d.faces ?? []).find((f: FaceRow) => f.name === name) ?? null;
        setFace(row);
        setMissing(!row);
      })
      .catch(() => { if (alive) setMissing(true); });
    return () => { alive = false; };
  }, [name]);

  if (missing) {
    return <p className="text-sm text-muted">This person is not on the list.</p>;
  }
  if (!face) {
    return <div className="flex h-40 items-center justify-center"><ZrkLoader /></div>;
  }

  return (
    <PersonEditDialog
      open
      employeeName={face.name}
      currentZones={face.zones || []}
      currentDesignation={face.designation || ""}
      currentCode={face.employee_code || ""}
      hasDevicePin={Boolean(face.has_device_pin)}
      currentStatus={face.hrm_status || "ACTIVE"}
      fingerprintEnrolled={Boolean(face.fingerprint_enrolled)}
      zkFaceEnrolled={Boolean(face.zk_face_enrolled)}
      onClose={() => router.push("/employees")}
      onSaved={() => router.push("/employees")}
    />
  );
}
