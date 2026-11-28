"use client";

/**
 * Centralised HW-584 / ESP relay boards for *camera* doors.
 *
 * A ZKTeco reader already fires the lock wired to that device, do not add
 * those doors here. Add a board, then assign it on Cameras ▸ Edit.
 */

import { RelaysManager } from "@/components/RelaysManager";
import { ListToolbar } from "@/components/filters/ListToolbar";

export default function HardwarePage() {
  return (
    <div className="page-shell space-y-4">
      <div className="page-header">
        <div>
          <h1 className="page-title">Hardware</h1>
          <p className="page-subtitle">
            Relay boards that a camera can open. Add a board here, then pick it
            on that camera&apos;s Edit dialog. ZKTeco readers open their own
            door, they do not use these boards.
          </p>
        </div>
      </div>
      <ListToolbar placeholder="Search relay boards…" />
      <RelaysManager />
    </div>
  );
}
