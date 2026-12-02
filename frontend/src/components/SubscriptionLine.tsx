import type { SubscriptionSummary } from "@/lib/types";
import { haVar } from "@/theme/tokens";

/** The calm sentence for a trial or an active subscription. Attention states use SubscriptionNotice instead. */
export function SubscriptionLine({ subscription }: { subscription: SubscriptionSummary | null }) {
  if (!subscription || (subscription.state !== "trial" && subscription.state !== "active")) return null;
  return <p className="max-w-prose text-pretty text-sm" style={{ color: haVar.textMuted }}>{subscription.text}</p>;
}
