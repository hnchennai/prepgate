import { Circle, CircleArrowRight, CircleCheck, CircleDot, CircleMinus, CircleQuestionMark, CircleX, Hourglass, TimerOff } from "lucide-react";
import type { StepStatus } from "@/lib/stage";
import { cn } from "@/lib/utils";

// Status is never colour alone (DESIGN.md section 2): every state has an icon and a word.
export const STEP_STATUS_WORD: Record<StepStatus, string> = {
  done: "Done",
  running: "Running",
  failed: "Failed",
  cancelled: "Cancelled",
  next: "Next",
  review: "Ready for review",
  expired: "Expired",
  unknown: "Could not be read",
  todo: "Not started",
};

const ICONS = {
  done: { Icon: CircleCheck, tone: "text-pass" },
  // Running and Next look different (0b review). The hourglass does not move: no spinners.
  running: { Icon: Hourglass, tone: "text-accent" },
  failed: { Icon: CircleX, tone: "text-fail" },
  cancelled: { Icon: CircleMinus, tone: "text-ink-muted" },
  next: { Icon: CircleArrowRight, tone: "text-accent" },
  review: { Icon: CircleDot, tone: "text-accent" },
  expired: { Icon: TimerOff, tone: "text-ink-muted" },
  unknown: { Icon: CircleQuestionMark, tone: "text-warn" },
  todo: { Icon: Circle, tone: "text-ink-muted" },
} as const;

export function StepStatusIcon({ status, className }: { status: StepStatus; className?: string }) {
  const { Icon, tone } = ICONS[status];
  return <Icon aria-hidden="true" className={cn("size-4 shrink-0", tone, className)} />;
}
