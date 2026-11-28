import { CheckCircle2, XCircle, Clock, AlertCircle, Wifi, WifiOff } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

type StatusType =
  | "granted"
  | "denied"
  | "pending"
  | "online"
  | "offline"
  | "enrolled"
  | "not_enrolled"
  | "active"
  | "warning"
  | "connecting";

const STATUS_MAP: Record<StatusType, {
  label: string;
  variant: "success" | "destructive" | "warning" | "muted" | "outline";
  Icon: React.ElementType;
}> = {
  granted:      { label: "Granted",      variant: "success",     Icon: CheckCircle2 },
  denied:       { label: "Denied",       variant: "destructive", Icon: XCircle },
  pending:      { label: "Pending",      variant: "warning",     Icon: Clock },
  online:       { label: "Online",       variant: "success",     Icon: Wifi },
  offline:      { label: "Offline",      variant: "destructive", Icon: WifiOff },
  enrolled:     { label: "Enrolled",     variant: "success",     Icon: CheckCircle2 },
  not_enrolled: { label: "Not Enrolled", variant: "muted",       Icon: AlertCircle },
  active:       { label: "Active",       variant: "success",     Icon: CheckCircle2 },
  warning:      { label: "Warning",      variant: "warning",     Icon: AlertCircle },
  connecting:   { label: "Connecting",   variant: "warning",     Icon: Clock },
};

interface StatusBadgeProps {
  status: StatusType;
  className?: string;
}

export function StatusBadge({ status, className }: StatusBadgeProps) {
  const cfg = STATUS_MAP[status] ?? STATUS_MAP.pending;
  const { label, variant, Icon } = cfg;

  return (
    <Badge variant={variant} className={cn("gap-1", className)}>
      <Icon size={11} strokeWidth={2} />
      {label}
    </Badge>
  );
}
