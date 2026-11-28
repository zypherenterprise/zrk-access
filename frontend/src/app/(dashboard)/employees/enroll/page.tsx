"use client";

import { useRouter } from "next/navigation";
import EnrollWizard from "@/components/EnrollWizard";

/** Standalone camera-face enrol page. ZK FP/face are enrolled on the reader. */
export default function CameraEnrollPage() {
  const router = useRouter();
  return (
    <div className="page-shell">
      <div className="page-header">
        <div>
          <h1 className="page-title">Enroll camera face</h1>
          <p className="page-subtitle">
            Guided webcam enrolment for ZRK Access door recognition.
            Enroll fingerprint and ZK face on the SpeedFace reader. ZRK Access harvests them automatically.
          </p>
        </div>
      </div>
      <EnrollWizard
        open
        onClose={() => router.push("/employees")}
        onSuccess={() => router.push("/employees")}
      />
    </div>
  );
}
