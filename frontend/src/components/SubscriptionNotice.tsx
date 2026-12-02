import { StatusIcon } from "./StatusIcon";
import type { Status, SubscriptionSummary } from "@/lib/types";
import { haVar, statusColor } from "@/theme/tokens";

const STATUS_FOR: Partial<Record<SubscriptionSummary["state"], Status>> = { expiring: "degraded", grace: "degraded", ended: "down" };

/** The subscription needs the owner's attention: expiring soon, overdue, or ended. Quiet states render nothing here. */
export function SubscriptionNotice({ subscription }: { subscription: SubscriptionSummary | null }) {
  const status = subscription ? STATUS_FOR[subscription.state] : undefined;
  if (!subscription || !status) return null;
  return (
    <section aria-label="Subscription" className="flex max-w-prose items-start gap-3 border-l-2 pl-3" style={{ borderLeftColor: statusColor[status] }}>
      <StatusIcon status={status} label />
      <p className="text-pretty" style={{ color: haVar.text }}>{subscription.text}</p>
    </section>
  );
}
