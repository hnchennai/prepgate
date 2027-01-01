import { CircleCheck, CircleX, TriangleAlert } from "lucide-react";
import type { Verdict } from "@/lib/readiness-view";
import { VERDICT_WORD } from "@/lib/readiness-words";
import { cn } from "@/lib/utils";

const ICONS = {
  ready: { Icon: CircleCheck, tone: "text-pass" },
  ready_with_fixes: { Icon: TriangleAlert, tone: "text-warn" },
  not_ready: { Icon: CircleX, tone: "text-fail" },
} as const;

/** A readiness verdict: an icon and the engine's verdict word, never colour alone (DESIGN.md section 2). */
export function VerdictLabel({ verdict, className, iconClassName }: { verdict: Verdict; className?: string; iconClassName?: string }) {
  const { Icon, tone } = ICONS[verdict];
  return (
    <span className={cn("inline-flex items-center gap-1.5", className)} data-testid="verdict" data-verdict={verdict}>
      <Icon aria-hidden="true" className={cn("size-4 shrink-0", tone, iconClassName)} />
      {VERDICT_WORD[verdict]}
    </span>
  );
}
