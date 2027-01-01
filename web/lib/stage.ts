// The run's stage, derived from job.json and the bundle (0b contract). Never stored.

export const STEP_NAMES = ["Upload", "Profile", "Mask", "Score", "Evidence"] as const;
export type StepName = (typeof STEP_NAMES)[number];

/**
 * done: finished. running, failed, cancelled: the job's state. next: the step to do now.
 * review: Mask after Inspect, waiting for the column review (D43). expired: the engine removed the
 * raw file at the idle limit, so this step can no longer run (scenario 8). unknown: job.json is there
 * and cannot be read, so whether this step runs is not known. todo: later.
 */
export type StepStatus = "done" | "running" | "failed" | "cancelled" | "next" | "review" | "expired" | "unknown" | "todo";

export interface Job {
  schema: 1;
  job: "inspect" | "apply";
  state: "running" | "done" | "failed" | "cancelled";
  error_code: string | null;
  started_at: string;
  finished_at: string | null;
  /** The engine step now running (2b contract), or null. */
  step: string | null;
  /** Data rows, set once ingest has completed (2b contract). A count, never a value. */
  rows: number | null;
}

export interface Stage {
  steps: { name: StepName; status: StepStatus }[];
  current: { name: StepName; status: StepStatus };
}

export interface StageInputs {
  hasRawFile: boolean;
  job: Job | null;
  /** job.json is there and cannot be read. */
  jobUnreadable?: boolean;
  bundleFiles: readonly string[];
  /** expired.json is there (2b contract). */
  expired?: boolean;
  /** The web stored an upload for this run, even if the engine has since removed the file. */
  uploaded?: boolean;
}

// Which job runs which steps: Inspect profiles, Apply masks, scores and draws the pack.
const STEP_JOB: Record<StepName, Job["job"] | null> = {
  Upload: null,
  Profile: "inspect",
  Mask: "apply",
  Score: "apply",
  Evidence: "apply",
};

function stepDone(name: StepName, { hasRawFile, job, bundleFiles, uploaded = false }: StageInputs): boolean {
  const has = (file: string) => bundleFiles.includes(file);
  switch (name) {
    case "Upload":
      // After Apply the raw file is deleted, so a job or a bundle also shows the upload happened.
      return uploaded || hasRawFile || job !== null || bundleFiles.length > 0;
    case "Profile":
      return has("profile.json") && has("findings.json");
    case "Mask":
      return has("dataset.parquet") && (has("masked.csv") || has("masked.xlsx"));
    case "Score":
      return has("scores.json");
    case "Evidence":
      return has("evidence_pack.pdf");
  }
}

/**
 * The step a running, failed or cancelled job shows on. Inspect: Profile. A running Apply: the first
 * Apply step not done. A failed or cancelled Apply: Mask, the first step it covers, because the
 * bundle files it leaves behind may be stale or half rewritten.
 */
function jobStep(job: Job, done: (name: StepName) => boolean): StepName {
  if (job.job === "inspect") return "Profile";
  const applySteps = STEP_NAMES.filter((name) => STEP_JOB[name] === "apply");
  if (job.state !== "running") return applySteps[0]!;
  return applySteps.find((name) => !done(name)) ?? applySteps[0]!;
}

export function deriveStage(inputs: StageInputs): Stage {
  const { job } = inputs;
  // A done Apply has run all its steps. A file it wrote that has gone since does not undo that, and
  // never makes the run ready for review again: the run page says which file is missing.
  const applied = job?.job === "apply" && job.state === "done";
  const done = (name: StepName) => (applied && STEP_JOB[name] === "apply") || stepDone(name, inputs);

  // The latest job, unless done, always shows on its step, whatever bundle files an earlier job left.
  // The steps after it read Not started.
  if (job !== null && job.state !== "done") {
    const target = jobStep(job, done);
    const at = STEP_NAMES.indexOf(target);
    const steps: Stage["steps"] = STEP_NAMES.map((name, i) => ({
      name,
      status: i < at ? (done(name) ? "done" : "todo") : i === at ? job.state : "todo",
    }));
    return { steps, current: { name: target, status: job.state } };
  }

  const steps: Stage["steps"] = [];
  let reachedOpenStep = false;
  for (const name of STEP_NAMES) {
    if (!reachedOpenStep && done(name)) {
      steps.push({ name, status: "done" });
      continue;
    }
    if (reachedOpenStep) {
      steps.push({ name, status: "todo" });
      continue;
    }
    reachedOpenStep = true;
    steps.push({ name, status: inputs.jobUnreadable ? "unknown" : inputs.expired ? "expired" : name === "Mask" ? "review" : "next" });
  }
  // Every file is there, and still nothing says that the job which wrote them has ended.
  if (inputs.jobUnreadable && !reachedOpenStep) steps[steps.length - 1]!.status = "unknown";
  const current = steps.find((s) => s.status !== "done") ?? steps[steps.length - 1]!;
  return { steps, current: { ...current } };
}

/** D43: the run offers its column review while Mask reads "Ready for review". */
export const reviewOffered = (stage: Stage) => stage.steps.some((s) => s.name === "Mask" && s.status === "review");
