"use client";

import { useAuth } from "@/lib/auth-context";
import { ProfileCard } from "../settings/sections/ProfileCard";

export default function ProfilePage() {
  const auth = useAuth();
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <div>
        <h1 className="text-2xl font-bold text-foreground">Profile</h1>
        <p className="mt-1 text-sm text-muted">
          {auth.primary
            ? "This account can change only its password."
            : "Your name, picture, and the email you use to sign in."}
        </p>
      </div>
      <ProfileCard />
    </div>
  );
}
