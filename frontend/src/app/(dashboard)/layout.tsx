import { DashboardShell } from "@/components/layout/DashboardShell";
import { ThemeProvider } from "@/lib/theme";
import { AuthProvider } from "@/lib/auth-context";
import { ToastProvider } from "@/lib/toast";

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <ThemeProvider>
      <AuthProvider>
        <ToastProvider>
          {/* BrandingProvider lives on the root layout so a Settings logo
              save also updates the tab favicon and the PWA install icons. */}
          <DashboardShell>{children}</DashboardShell>
        </ToastProvider>
      </AuthProvider>
    </ThemeProvider>
  );
}
