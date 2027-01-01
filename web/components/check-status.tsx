import { CircleCheck, CircleHelp, CircleMinus, Info, TriangleAlert } from "lucide-react";
import { CHECK_STATUS_WORD, type CheckStatus } from "@/lib/bundle-words";
import { cn } from "@/lib/utils";

const ICONS = {
  passed: { Icon: CircleCheck, tone: "text-pass" },
  warning: { Icon: TriangleAlert, tone: "text-warn" },
  // D52: something found, at a 98% pass share or more. Neutral ink, not the warning colour.
  minor: { Icon: Info, tone: "text-ink" },
  not_run: { Icon: CircleMinus, tone: "text-ink-muted" },
  not_evaluable: { Icon: CircleHelp, tone: "text-ink-muted" },
} as const;

/** A check's status: an icon and a word, never colour alone (DESIGN.md section 2). */
export function CheckStatusLabel({ status, label }: { status: CheckStatus; label?: string }) {
  const { Icon, tone } = ICONS[status];
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <Icon aria-hidden="true" className={cn("size-4 shrink-0", tone)} />
      {label ?? CHECK_STATUS_WORD[status]}
    </span>
  );
}
