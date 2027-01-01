import Link from "next/link";
import type { Stage, StepName } from "@/lib/stage";
import { cn } from "@/lib/utils";
import { STEP_STATUS_WORD, StepStatusIcon } from "./step-status";

/**
 * DESIGN.md section 4: Upload, Profile, Mask, Score, Evidence. Where a run is and what is done.
 * `links`: a page a step opens once it is done (slice 4b: Score opens the readiness page).
 */
export function Stepper({ stage, detail, links }: { stage: Stage; detail?: string; links?: Partial<Record<StepName, string>> }) {
  return (
    <ol
      aria-label="Run progress"
      className="grid grid-cols-[minmax(0,1fr)] rounded-lg border border-rule bg-surface min-[701px]:grid-cols-5"
    >
      {stage.steps.map((step) => {
        const isCurrent = step.name === stage.current.name && step.status !== "done";
        return (
          <li
            key={step.name}
            aria-current={isCurrent ? "step" : undefined}
            className={cn(
              "grid gap-0.5 border-b border-rule px-4 py-3 last:border-b-0 min-[701px]:border-r min-[701px]:border-b-0 min-[701px]:last:border-r-0",
              isCurrent && "bg-accent-soft",
              step.status === "todo" && "text-ink-muted",
            )}
          >
            <span className="flex items-center gap-1.5 font-medium">
              <StepStatusIcon status={step.status} />
              {step.status === "done" && links?.[step.name] ? (
                <Link href={links[step.name]!} className="underline underline-offset-2" data-testid={`step-link-${step.name}`}>
                  {step.name}
                </Link>
              ) : (
                step.name
              )}
            </span>
            <span className="text-caption text-ink-muted">{STEP_STATUS_WORD[step.status]}</span>
            {/* The running step also shows the engine step and the rows read (DESIGN.md section 7). */}
            {detail && step.status === "running" ? (
              <span className="text-caption text-ink-muted tabular-nums" data-testid="step-detail">
                {detail}
              </span>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
