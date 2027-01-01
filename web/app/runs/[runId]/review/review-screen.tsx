"use client";

import { CircleX, Lock } from "lucide-react";
import { unstable_rethrow } from "next/navigation";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { PendingButton } from "@/components/pending-button";
import { PiiTag } from "@/components/pii-tag";
import type { CodeWords } from "@/lib/error-codes";
import { DIRECT_PII, PII_LABEL } from "@/lib/inspect-view";
import {
  ACTION_WORDS,
  actionNow,
  confirmHighRoles,
  consequenceLines,
  draftBody,
  draftFromReview,
  groupColumns,
  notEditableWords,
  orderedWhy,
  planHighRoles,
  problemWords,
  RAW_FILE_DELETED,
  skippedWords,
  summaryLines,
  WHY_WORDS,
  WITHHELD_WORDS,
  withAction,
  withClass,
  withRole,
  withText,
  type Block,
  type Draft,
  type DraftColumn,
  type Problem,
  type Review,
  type ReviewColumn,
  type TextField,
  type WhyCode,
} from "@/lib/review-view";
import { applyReview, checkReviewAgain, saveReviewDraft, type SaveOutcome } from "./actions";

// The review screen (slice 3b-2, D56 to D63). The draft on screen is the person's: every change
// saves the whole draft at once (D59), one save at a time, and only the answer to the newest draft
// is shown. What Apply will do comes from the last saved state, never worked out here.
//
// Fix round 1. Each row is memoised and holds its own typed text until the field is left, so a
// keystroke renders one row (item 6). Rows keep the order the page first loaded with (item 9).
// Every id is made from the column's position, never its name (items 7 and 10).

export interface Role {
  id: string;
  label: string;
  /** May more than one column hold it (D66). */
  multiple: boolean;
}

type Status = "idle" | "saving" | "saved" | "refused" | "failed";

const NOT_SENT: CodeWords = { what: "The change did not reach the web app. Nothing was saved.", next: "Press Save again." };
const APPLY_NOT_SENT: CodeWords = { what: "The press did not reach the web app. Apply did not start.", next: "Press Apply again." };
const CHECK_NOT_SENT: CodeWords = { what: "The press did not reach the web app.", next: "Press Check again." };
const APPLY_RACED: CodeWords = { what: "The review changed while Apply was starting.", next: "Press Apply again." };
const APPLY_BLOCKED: CodeWords = { what: "Apply did not open. Something listed at the top blocks it.", next: "Fix each one, then press Apply again." };
const APPLY_UNSAVED: CodeWords = { what: "Apply did not open. The last change is not saved.", next: "Save it from the bar at the top, then press Apply again." };
const FIELD_WORDS: Record<string, string> = {
  role: "Role",
  pii_class: "Class",
  masking_action: "Masking",
  keep_reason: "Keep reason",
  description: "Description",
  pii_cleared: "Cleared",
  position: "Position",
};
const UNKNOWN_LOCK = "The review can no longer change. Press Check again to see why.";
const RESET_WORDS = "The masking choice was reset because the class changed.";
const SETTLE_WORDS = "Pick a class or an action to settle this column.";
const EMPTY_PROBLEMS: Problem[] = [];
const EMPTY_BLOCKS: Block[] = [];

const key = (position: number, field: TextField) => `${position}:${field}`;
const rowId = (position: number) => `col-${position}`;
const nameId = (position: number) => `col-${position}-name`;
const controlId = (position: number, field: string) => `col-${position}-${field}`;
const labelId = (position: number, field: string) => `col-${position}-${field}-label`;

function statusWords(status: Status, problems: number): string {
  switch (status) {
    case "idle":
      return "Each change saves as you make it.";
    case "saving":
      return "Saving…";
    case "saved":
      return "All changes saved.";
    case "failed":
      return "Not saved.";
    case "refused":
      return problems === 1 ? "Not saved. 1 problem, listed below." : `Not saved. ${problems} problems, listed below.`;
  }
}

function withheldOf(review: Review): Set<string> {
  const held = new Set<string>();
  for (const c of review.columns) {
    if (c.keep_reason_withheld) held.add(key(c.position, "keep_reason"));
    if (c.description_withheld) held.add(key(c.position, "description"));
  }
  return held;
}

/** The new review, with each column that did not change kept as the same object, so its row does not render. */
function reconcile(prev: Review, next: Review): Review {
  const before = new Map(prev.columns.map((c) => [c.position, c]));
  const columns = next.columns.map((c) => {
    const old = before.get(c.position);
    return old && JSON.stringify(old) === JSON.stringify(c) ? old : c;
  });
  return { ...next, columns };
}

function byPosition<T extends { position: number | null }>(items: readonly T[]): Map<number, T[]> {
  const map = new Map<number, T[]>();
  for (const item of items) {
    if (item.position === null) continue;
    map.set(item.position, [...(map.get(item.position) ?? []), item]);
  }
  return map;
}

export function ReviewScreen({
  head,
  runId,
  initial,
  names,
  roles,
  outcomeLabel,
  outcomeProtected,
  expiredLine,
  expiredWhy,
}: {
  /** The page's title and what stands under it. The link to Apply is drawn beside it. */
  head: ReactNode;
  runId: string;
  initial: Review;
  /** Column names by position, from columns.json. Never sent anywhere. */
  names: Record<number, string>;
  /** The dictionary's roles for the picker (outcome left out). */
  roles: Role[];
  outcomeLabel: string;
  /** After Apply has finished: the outcome column's protected flag as Apply wrote it. Else null. */
  outcomeProtected: boolean | null;
  /** The run page's expired line, for an expired run. */
  expiredLine: string | null;
  /** Why it expired, with the limit its record holds. */
  expiredWhy?: string;
}) {
  const [review, setReviewState] = useState(initial);
  const [draft, setDraft] = useState(() => draftFromReview(initial));
  // A withheld text shows the refusal until a save sends that field again (item 17).
  const [withheld, setWithheld] = useState(() => withheldOf(initial));
  const [status, setStatusState] = useState<Status>("idle");
  const [failure, setFailure] = useState<CodeWords | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [lockedUnknown, setLockedUnknown] = useState(false);
  const [applyProblem, setApplyProblem] = useState<CodeWords | null>(null);
  const [checkProblem, setCheckProblem] = useState<CodeWords | null>(null);
  const [skipped, setSkipped] = useState<number | null>(null);
  // Bumped when the draft is replaced from a fresh review: each row starts again from it.
  const [generation, setGeneration] = useState(0);
  // Item 9: the groups as first loaded, for the page's life.
  const [groups] = useState(() => {
    const { decision, other } = groupColumns(initial);
    return { decision: decision.map((c) => c.position), other: other.map((c) => c.position) };
  });

  const draftRef = useRef(draft);
  const reviewRef = useRef(review);
  const statusRef = useRef<Status>("idle");
  const latest = useRef({ version: 0, draft });
  const running = useRef(false);
  const waiting = useRef<(() => void)[]>([]);
  const lockedRef = useRef(!initial.editable);
  const dirty = useRef(new Set<string>());
  const barRef = useRef<HTMLDivElement>(null);
  const blockingRef = useRef<HTMLElement>(null);

  const editable = review.editable && !lockedUnknown;

  function setReview(next: Review) {
    const merged = reconcile(reviewRef.current, next);
    reviewRef.current = merged;
    setReviewState(merged);
  }

  function setStatus(next: Status) {
    statusRef.current = next;
    setStatusState(next);
  }

  function showDraft(next: Draft) {
    draftRef.current = next;
    setDraft(next);
  }

  /** The draft starts again from a review just read: rows drop their typed text. */
  function restartFrom(fresh: Review) {
    setReview(fresh);
    showDraft(draftFromReview(fresh));
    setWithheld(withheldOf(fresh));
    dirty.current.clear();
    setGeneration((g) => g + 1);
  }

  /** The page turns read-only from the review just read (D59). Without one, it says to check again. */
  function lockFrom(fresh: Review | null) {
    lockedRef.current = true;
    if (fresh === null) {
      setLockedUnknown(true);
    } else {
      restartFrom(fresh);
      if (fresh.editable) setLockedUnknown(true);
    }
    setStatus("idle");
    setFailure(null);
    setProblems([]);
  }

  function settle(outcome: Exclude<SaveOutcome, { kind: "read_only" }>, sent: Draft) {
    if (outcome.kind === "saved") {
      setReview(outcome.review);
      setStatus("saved");
      setProblems([]);
      setFailure(null);
      // Item 17: a withheld text's notice goes once a save has sent that field.
      setWithheld((held) => {
        const next = new Set(
          [...held].filter((k) => {
            const [position, field] = k.split(":") as [string, TextField];
            return (sent.get(Number(position))?.[field] ?? null) === null;
          }),
        );
        return next.size === held.size ? held : next;
      });
    } else if (outcome.kind === "refused") {
      setProblems(outcome.problems);
      setStatus("refused");
      setFailure(null);
    } else {
      setFailure(outcome.words);
      setStatus("failed");
    }
  }

  /** Saves the newest draft, one save at a time. An answer to an older draft is not shown. */
  async function pump() {
    running.current = true;
    try {
      for (;;) {
        const { version, draft: sent } = latest.current;
        let outcome: SaveOutcome;
        try {
          outcome = await saveReviewDraft(runId, draftBody(sent));
        } catch (error) {
          unstable_rethrow(error);
          outcome = { kind: "failed", words: NOT_SENT };
        }
        if (outcome.kind === "read_only") {
          lockFrom(outcome.review);
          break;
        }
        if (version !== latest.current.version) continue;
        settle(outcome, sent);
        break;
      }
    } finally {
      running.current = false;
      const done = waiting.current;
      waiting.current = [];
      for (const resolve of done) resolve();
    }
  }

  function save(next: Draft): Promise<void> {
    if (lockedRef.current) return Promise.resolve();
    latest.current = { version: latest.current.version + 1, draft: next };
    setStatus("saving");
    const done = new Promise<void>((resolve) => waiting.current.push(resolve));
    if (!running.current) void pump();
    return done;
  }

  /** Resolves once no save is in flight. */
  function settled(): Promise<void> {
    if (!running.current) return Promise.resolve();
    return new Promise<void>((resolve) => waiting.current.push(resolve));
  }

  function change(next: Draft): Promise<void> {
    if (lockedRef.current || next === draftRef.current) return Promise.resolve();
    showDraft(next);
    return save(next);
  }

  const columnAt = (position: number) => reviewRef.current.columns.find((c) => c.position === position);

  // The rows' callbacks never change, so a memoised row renders only when its own props do.
  const api = useRef<{
    role: (p: number, v: string) => void;
    klass: (p: number, v: string) => void;
    action: (p: number, v: string, reason: string) => void;
    commit: (p: number, f: TextField, v: string) => void;
  } | null>(null);
  useEffect(() => {
    api.current = {
      role: (position, value) => void change(withRole(draftRef.current, position, value === "" ? null : value)),
      klass: (position, value) => void change(withClass(draftRef.current, position, value === "" ? null : value)),
      action: (position, value, reason) => void change(withAction(draftRef.current, position, value === "" ? null : value, reason, columnAt(position)?.default_action)),
      commit: (position, field, value) => {
        dirty.current.delete(key(position, field));
        const d = draftRef.current;
        const column = columnAt(position);
        // Item 12: a keep reason is sent with Keep only.
        if (field === "keep_reason" && (!column || actionNow(column, d.get(position)) !== "keep")) return;
        const saved = d.get(position)?.[field] ?? null;
        const typed = value.trim() === "" ? null : value;
        if (typed === saved) return;
        void change(withText(d, position, field, value));
      },
    };
  });
  const onRole = useCallback((p: number, v: string) => api.current?.role(p, v), []);
  const onClass = useCallback((p: number, v: string) => api.current?.klass(p, v), []);
  const onAction = useCallback((p: number, v: string, reason: string) => api.current?.action(p, v, reason), []);
  const onCommit = useCallback((p: number, f: TextField, v: string) => api.current?.commit(p, f, v), []);
  const onDirty = useCallback((p: number, f: TextField, isDirty: boolean) => {
    if (isDirty) dirty.current.add(key(p, f));
    else dirty.current.delete(key(p, f));
  }, []);

  // Item 11: leaving the page asks first while something typed or chosen is not saved.
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (lockedRef.current) return;
      if (dirty.current.size > 0 || running.current || statusRef.current === "failed" || statusRef.current === "refused") {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, []);

  /** Item 8: the Apply opener waits for the pending save, then opens only if nothing blocks. */
  async function beforeApply(): Promise<boolean> {
    setApplyProblem(null);
    await settled();
    if (lockedRef.current) return false;
    if (statusRef.current === "failed" || statusRef.current === "refused") {
      setApplyProblem(APPLY_UNSAVED);
      return false;
    }
    if (reviewRef.current.blocking.length > 0) {
      setApplyProblem(APPLY_BLOCKED);
      blockingRef.current?.focus();
      return false;
    }
    return true;
  }

  async function pressApply() {
    setApplyProblem(null);
    try {
      const outcome = await applyReview(runId);
      const fresh = outcome.kind === "failed" ? null : outcome.review;
      if (fresh) {
        if (fresh.editable) setReview(fresh);
        else lockFrom(fresh);
      }
      if (outcome.kind === "incomplete") {
        // Item 18: nothing blocks in the review read again, so it changed in between.
        if (fresh && fresh.blocking.length === 0) setApplyProblem(APPLY_RACED);
        else
          setApplyProblem({
            what: "Apply did not start. The saved review holds a choice Apply cannot take.",
            next: fresh ? "Fix each one listed at the top, then press Apply again." : "Reload the page to see what to fix.",
          });
      } else {
        setApplyProblem(outcome.words);
      }
    } catch (error) {
      unstable_rethrow(error);
      setApplyProblem(APPLY_NOT_SENT);
    }
  }

  /** Item 22: reads the review again; a page that can change again takes the fresh review. */
  async function checkAgain() {
    setCheckProblem(null);
    try {
      const outcome = await checkReviewAgain(runId);
      if (outcome.kind === "failed") {
        setCheckProblem(outcome.words);
        return;
      }
      const fresh = outcome.review;
      if (fresh.editable) {
        lockedRef.current = false;
        setLockedUnknown(false);
      }
      restartFrom(fresh);
      setStatus("idle");
    } catch (error) {
      unstable_rethrow(error);
      setCheckProblem(CHECK_NOT_SENT);
    }
  }

  const onceOnly = useMemo(() => new Set(roles.filter((r) => !r.multiple).map((r) => r.id)), [roles]);
  // With no role list, the once-only flags are not known, so no bulk confirm is offered (D66).
  const plan = editable && roles.length > 0 ? planHighRoles(review, draft, onceOnly) : { confirm: [], skip: [] };
  const problemsByRow = useMemo(() => byPosition(problems), [problems]);
  const blocksByRow = useMemo(() => byPosition(review.blocking), [review.blocking]);
  const columns = useMemo(() => new Map(review.columns.map((c) => [c.position, c])), [review.columns]);
  const decisionSet = useMemo(() => new Set(groups.decision), [groups]);
  const nameOf = (position: number) => names[position] ?? null;
  const showHigh = plan.confirm.length > 0;
  const showSaveAgain = status === "failed" && failure !== null;

  // Item 9: a button pressed and then gone leaves focus on the status bar.
  const shown = useRef({ high: showHigh, again: showSaveAgain });
  useEffect(() => {
    const was = shown.current;
    shown.current = { high: showHigh, again: showSaveAgain };
    if ((was.high && !showHigh) || (was.again && !showSaveAgain)) {
      const active = document.activeElement;
      if (active === null || active === document.body) barRef.current?.focus();
    }
  }, [showHigh, showSaveAgain]);

  const whole = problems.filter((p) => p.position === null);
  const placed = problems.filter((p) => p.position !== null);
  const readOnlyWords = review.not_editable_because && !lockedUnknown ? notEditableWords(review.not_editable_because, expiredWhy) : UNKNOWN_LOCK;
  const canCheck = lockedUnknown || review.not_editable_because === "busy" || review.not_editable_because === "job_running";

  const rowOf = (position: number) => {
    const column = columns.get(position);
    if (!column) return null;
    const isOutcome = position === review.outcome_position;
    return (
      <ColumnRow
        key={`${generation}:${position}`}
        column={column}
        chosen={draft.get(position)}
        name={nameOf(position)}
        isOutcome={isOutcome}
        outcomeLabel={outcomeLabel}
        outcomeProtected={isOutcome ? outcomeProtected : null}
        editable={editable}
        roles={roles}
        problems={problemsByRow.get(position) ?? EMPTY_PROBLEMS}
        blocks={blocksByRow.get(position) ?? EMPTY_BLOCKS}
        withheldReason={withheld.has(key(position, "keep_reason"))}
        withheldDescription={withheld.has(key(position, "description"))}
        firstInDecision={decisionSet.has(position)}
        onRole={onRole}
        onClass={onClass}
        onAction={onAction}
        onCommit={onCommit}
        onDirty={onDirty}
      />
    );
  };

  return (
    <div className="grid gap-6">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="grid min-w-0 gap-6">{head}</div>
        {/* A review can be long. The browser moves the focus too, as the part it names can take it. */}
        {editable ? <a href={`#${APPLY_ID}`}>Go to Apply</a> : null}
      </div>

      {editable ? null : (
        <section className="grid justify-items-start gap-2 rounded-lg border border-rule bg-surface p-4" data-testid="read-only">
          <p className="flex items-start gap-2 font-medium">
            <Lock aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-ink-muted" />
            {review.not_editable_because === "expired" && expiredLine ? expiredLine : "This review is read-only."}
          </p>
          <p className="text-ink-muted">{readOnlyWords}</p>
          {canCheck ? <PendingButton variant="secondary" label="Check again" pendingLabel="Checking…" action={checkAgain} /> : null}
          {checkProblem ? (
            <div role="alert" className="grid gap-0.5" data-testid="check-problem">
              <p className="font-medium text-fail">{checkProblem.what}</p>
              <p className="text-ink-muted">{checkProblem.next}</p>
            </div>
          ) : null}
        </section>
      )}

      {editable ? (
        <div ref={barRef} tabIndex={-1} className="sticky top-0 z-10 grid justify-items-start gap-2 border-b border-rule bg-paper py-3 outline-none" data-testid="status-bar">
          <p className="font-medium" role="status" data-testid="save-status">
            {statusWords(status, problems.length)}
          </p>
          {showSaveAgain ? (
            <div role="alert" className="grid justify-items-start gap-2" data-testid="save-problem">
              <p className="flex items-start gap-2 font-medium text-fail">
                <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                {failure.what}
              </p>
              <p className="text-ink-muted">{failure.next}</p>
              <PendingButton label="Save again" pendingLabel="Saving…" action={() => save(draftRef.current)} />
            </div>
          ) : null}
        </div>
      ) : null}

      {editable && problems.length > 0 ? (
        <section className="grid gap-2" data-testid="refused-list" aria-labelledby="refused-title">
          <h2 id="refused-title" className="text-section">
            Not saved because of
          </h2>
          {whole.map((p, i) => (
            <p key={`whole:${i}`} role="alert" className="flex items-start gap-2 font-medium text-fail" data-testid="whole-review-problem">
              <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              {problemWords(p)}
            </p>
          ))}
          <ul className="grid gap-1.5">
            {placed.map((p, i) => (
              <li key={`placed:${i}`} className="grid gap-0.5" data-testid="top-problem">
                <ProblemPlace position={p.position!} field={p.field} name={nameOf(p.position!)} linked={columns.has(p.position!)} />
                <span className="text-fail">{problemWords(p)}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {editable && review.blocking.length > 0 ? (
        <section ref={blockingRef} tabIndex={-1} className="grid gap-2 outline-none" data-testid="blocking" aria-labelledby="blocking-title">
          <h2 id="blocking-title" className="text-section">
            Before Apply can start
          </h2>
          <ul className="grid gap-1.5">
            {review.blocking.map((b) => (
              <li key={`${b.position}:${b.field}:${b.code}`} className="grid gap-0.5">
                <ProblemPlace position={b.position} field={b.field} name={nameOf(b.position)} linked={columns.has(b.position)} />
                <span className="text-ink-muted">{problemWords({ position: b.position, field: b.field, code: b.code })}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {showHigh || skipped !== null ? (
        <div className="grid justify-items-start gap-1">
          {showHigh ? (
            <PendingButton
              label={`Confirm high-confidence roles (${plan.confirm.length})`}
              pendingLabel="Confirming roles…"
              action={() => {
                const { draft: next, skipped: left } = confirmHighRoles(reviewRef.current, draftRef.current, onceOnly);
                setSkipped(left > 0 ? left : null);
                return change(next);
              }}
            />
          ) : null}
          {showHigh ? <p className="text-caption text-ink-muted">Each column with a high-confidence suggestion and no role chosen takes the suggested role.</p> : null}
          {skipped !== null ? (
            <p className="text-ink-muted" data-testid="skipped">
              {skippedWords(skipped)}
            </p>
          ) : null}
        </div>
      ) : null}

      <section className="grid gap-3" data-testid="group-decision" aria-labelledby="group-decision-title">
        <h2 id="group-decision-title" className="text-section">
          Needs a decision <span className="text-body text-ink-muted tabular-nums">({groups.decision.length})</span>
        </h2>
        {groups.decision.length === 0 ? <p className="text-ink-muted">No column needs a decision.</p> : null}
        <ol className="grid gap-3">{groups.decision.map(rowOf)}</ol>
      </section>

      <section className="grid gap-3" data-testid="group-other" aria-labelledby="group-other-title">
        <h2 id="group-other-title" className="text-section">
          Every other column <span className="text-body text-ink-muted tabular-nums">({groups.other.length})</span>
        </h2>
        <p className="text-ink-muted">Only the role is asked for here. A column that holds personal data can be given a class, and then its masking. It moves to Needs a decision when the page next loads.</p>
        <ol className="grid gap-3">{groups.other.map(rowOf)}</ol>
      </section>

      {editable ? (
        <section id={APPLY_ID} tabIndex={-1} className="grid scroll-mt-24 justify-items-start gap-3 rounded-lg border border-rule bg-surface p-6" aria-labelledby="apply-title">
          <h2 id="apply-title" className="text-section">
            Apply
          </h2>
          {applyProblem ? (
            <div role="alert" className="grid gap-1" data-testid="apply-problem">
              <p className="flex items-start gap-2 font-medium text-fail">
                <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                {applyProblem.what}
              </p>
              <p className="text-ink-muted">{applyProblem.next}</p>
            </div>
          ) : null}
          <p className="text-ink-muted">
            {review.blocking.length > 0 ? "Apply starts once each item listed at the top is fixed." : "Apply masks the file as this review says, scores it and writes the evidence pack."}
          </p>
          <ConfirmDialog
            opener="Apply"
            tone="primary"
            beforeOpen={beforeApply}
            title="Start Apply?"
            body={<ApplySummary review={review} />}
            keepLabel="Back to the review"
            confirmLabel="Start Apply"
            confirmPendingLabel="Starting Apply…"
            confirm={pressApply}
          />
        </section>
      ) : null}
    </div>
  );
}

/** A problem's column and field, linked to its row by position (item 7). */
function ProblemPlace({ position, field, name, linked }: { position: number; field: string | null; name: string | null; linked: boolean }) {
  const where = (
    <>
      <ColumnName name={name} position={position} />, {field === null ? "the column" : (FIELD_WORDS[field] ?? "a field")}
    </>
  );
  return linked ? (
    <a href={`#${rowId(position)}`} data-testid="problem-link">
      {where}
    </a>
  ) : (
    <span>{where}</span>
  );
}

function ApplySummary({ review }: { review: Review }) {
  return (
    <>
      <dl className="grid grid-cols-[1fr_auto] gap-x-6 gap-y-1">
        {summaryLines(review.summary).map((line) => (
          <div key={line.label} className="contents">
            <dt>{line.label}</dt>
            <dd className="text-right tabular-nums">{line.value}</dd>
          </div>
        ))}
      </dl>
      <p>{RAW_FILE_DELETED}</p>
    </>
  );
}

function ColumnName({ name, position, id }: { name: string | null; position: number; id?: string }) {
  return name === null ? (
    <span id={id}>Column {position}</span>
  ) : (
    <span id={id} className="font-mono text-mono break-all" data-testid="column-name">
      {name}
    </span>
  );
}

function WhyTags({ column, why }: { column: ReviewColumn; why: WhyCode[] }) {
  // Item 1: every tag the GET sends, in the contract's order. None is dropped.
  if (why.length === 0) return null;
  return (
    <span className="flex flex-wrap gap-1.5">
      {why.map((code) =>
        code === "pii" ? (
          <span key={code} data-testid="why-tag" data-why={code}>
            {column.pii_class ? <PiiTag tag={{ pii: column.pii_class, label: PII_LABEL[column.pii_class] ?? "PII", direct: (DIRECT_PII as readonly string[]).includes(column.pii_class) }} /> : null}
          </span>
        ) : (
          <span key={code} data-testid="why-tag" data-why={code} className="inline-block rounded-full border border-rule px-2.5 text-caption leading-[18px] font-medium whitespace-nowrap text-ink-muted">
            {WHY_WORDS[code]}
          </span>
        ),
      )}
    </span>
  );
}

function FieldProblems({ problems, field }: { problems: Problem[]; field: string }) {
  const mine = problems.filter((p) => p.field === field);
  return mine.map((p, i) => (
    <p key={`${field}:${i}`} role="alert" className="flex items-start gap-1.5 text-caption font-medium text-fail" data-problem={field}>
      <CircleX aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
      {problemWords(p)}
    </p>
  ));
}

const APPLY_ID = "apply";
const SELECT = "h-9 w-full min-w-0 rounded-md border border-field-border bg-surface px-2 text-body disabled:cursor-not-allowed disabled:opacity-40";
const INPUT = "h-9 w-full min-w-0 rounded-md border border-field-border bg-surface px-2 text-body disabled:cursor-not-allowed disabled:opacity-40";

interface Option {
  value: string;
  label: string;
}

interface RowProps {
  column: ReviewColumn;
  chosen: Readonly<DraftColumn> | undefined;
  name: string | null;
  isOutcome: boolean;
  outcomeLabel: string;
  outcomeProtected: boolean | null;
  editable: boolean;
  roles: Role[];
  problems: Problem[];
  blocks: Block[];
  withheldReason: boolean;
  withheldDescription: boolean;
  /** In "Needs a decision" as the page first loaded. */
  firstInDecision: boolean;
  onRole: (position: number, value: string) => void;
  onClass: (position: number, value: string) => void;
  onAction: (position: number, value: string, reason: string) => void;
  onCommit: (position: number, field: TextField, value: string) => void;
  onDirty: (position: number, field: TextField, dirty: boolean) => void;
}

const ColumnRow = memo(function ColumnRow({
  column,
  chosen,
  name,
  isOutcome,
  outcomeLabel,
  outcomeProtected,
  editable,
  roles,
  problems,
  blocks,
  withheldReason,
  withheldDescription,
  firstInDecision,
  onRole,
  onClass,
  onAction,
  onCommit,
  onDirty,
}: RowProps) {
  const p = column.position;
  // Items 6 and 12: the typed text lives here. The keep reason stays while the action is not Keep.
  const [reason, setReason] = useState(chosen?.keep_reason ?? "");
  const [description, setDescription] = useState(chosen?.description ?? "");
  const [reset, setReset] = useState(false);

  let why = orderedWhy(column);
  // 3b contract note: once Apply has finished, the outcome column's protected flag is the one Apply wrote.
  if (isOutcome && outcomeProtected !== null) {
    why = why.filter((w) => w !== "protected");
    if (outcomeProtected) why = orderedWhy({ ...column, why: [...why, "protected"] });
  }
  const role = chosen?.role ?? "";
  const roleOptions: Option[] = [{ value: "", label: "Not confirmed" }, { value: "none", label: "No role" }, ...roles.map((r) => ({ value: r.id, label: r.label }))];
  if (role !== "" && !roleOptions.some((o) => o.value === role)) roleOptions.push({ value: role, label: role });
  // Item 2: the detected class is an option of its own, so confirming it is a choice (D65).
  const detected = column.detected_class;
  const confirmable = detected !== null && (DIRECT_PII as readonly string[]).includes(detected);
  const classOptions: Option[] = [
    { value: "", label: "No class chosen" },
    ...(confirmable ? [{ value: detected, label: `${PII_LABEL[detected] ?? detected} (detected), confirm` }] : []),
    ...DIRECT_PII.filter((c) => c !== detected).map((c) => ({ value: c, label: PII_LABEL[c] ?? c })),
  ];
  const klass = chosen?.pii_class ?? "";
  if (klass !== "" && !classOptions.some((o) => o.value === klass)) classOptions.push({ value: klass, label: klass });
  const action = chosen?.masking_action ?? "";
  const actionOptions: Option[] = [{ value: "", label: `Default (${ACTION_WORDS[column.default_action].label})` }, ...column.offered_actions.map((a) => ({ value: a, label: ACTION_WORDS[a].label }))];
  if (action !== "" && !actionOptions.some((o) => o.value === action)) actionOptions.push({ value: action, label: action });
  // Item 1: the masking picker shows for a class, a chosen action, or a column in the group.
  const showMasking =
    firstInDecision || column.group === "decision" || column.pii_class !== null || (chosen?.pii_class ?? null) !== null || column.action_source === "user" || (chosen?.masking_action ?? null) !== null;
  const keepNow = actionNow(column, chosen) === "keep";
  const showReason = !isOutcome && (withheldReason || (keepNow && (column.needs_reason || chosen?.masking_action === "keep" || (chosen?.keep_reason ?? null) !== null)));
  const flagged = column.why.includes("needs_review");

  const select = (field: "role" | "pii_class" | "masking_action", label: string, value: string, options: Option[], onChange: (v: string) => void, mark?: (o: Option) => string) => (
    <div className="grid gap-1">
      <label id={labelId(p, field)} htmlFor={controlId(p, field)} className="text-caption text-ink-muted">
        {label}
      </label>
      <select
        id={controlId(p, field)}
        aria-labelledby={`${nameId(p)} ${labelId(p, field)}`}
        className={SELECT}
        data-field={field}
        disabled={!editable}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {mark ? mark(o) : o.label}
          </option>
        ))}
      </select>
      <FieldProblems problems={problems} field={field} />
    </div>
  );

  const textField = (field: TextField, label: string, value: string, setValue: (v: string) => void, isWithheld: boolean) => {
    const saved = chosen?.[field] ?? "";
    return (
      <div className="grid gap-1">
        <label id={labelId(p, field)} htmlFor={controlId(p, field)} className="text-caption text-ink-muted">
          {label}
        </label>
        <input
          id={controlId(p, field)}
          type="text"
          className={INPUT}
          data-field={field}
          disabled={!editable}
          value={value}
          aria-labelledby={`${nameId(p)} ${labelId(p, field)}`}
          aria-describedby={isWithheld ? `${controlId(p, field)}-withheld` : undefined}
          onChange={(e) => {
            setValue(e.target.value);
            onDirty(p, field, e.target.value !== saved);
          }}
          onBlur={(e) => onCommit(p, field, e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              onCommit(p, field, e.currentTarget.value);
            }
          }}
        />
        {isWithheld ? (
          <p id={`${controlId(p, field)}-withheld`} className="text-caption font-medium text-fail">
            {WITHHELD_WORDS}
          </p>
        ) : null}
        <FieldProblems problems={problems} field={field} />
      </div>
    );
  };

  return (
    <li id={rowId(p)} className="grid scroll-mt-24 gap-3 rounded-lg border border-rule bg-surface p-4" data-testid={`review-row-${p}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <ColumnName name={name} position={p} id={nameId(p)} />
        <WhyTags column={column} why={why} />
      </div>
      {flagged && !isOutcome ? (
        <p className="text-caption text-ink-muted" data-testid="settle-hint">
          {SETTLE_WORDS}
        </p>
      ) : null}
      <div className="grid gap-3 min-[701px]:grid-cols-3">
        {isOutcome ? (
          <div className="grid gap-1 min-[701px]:col-span-3">
            <span className="text-caption text-ink-muted">Role</span>
            <span className="font-medium">{outcomeLabel}</span>
            <span className="text-caption text-ink-muted">Named as the outcome at upload. Its role, class and masking stay as they are.</span>
          </div>
        ) : (
          <>
            {select("role", "Role", role, roleOptions, (v) => onRole(p, v), (o) => (o.value !== "" && o.value === column.role_suggestion?.role ? `${o.label} (suggested)` : o.label))}
            {select("pii_class", "Class", klass, classOptions, (v) => {
              setReset((chosen?.masking_action ?? null) !== null);
              onClass(p, v);
            })}
            {showMasking
              ? select("masking_action", "Masking", action, actionOptions, (v) => {
                  setReset(false);
                  onAction(p, v, reason);
                })
              : null}
          </>
        )}
      </div>
      {reset ? (
        <p className="text-caption text-ink-muted" data-testid="reset-note">
          {RESET_WORDS}
        </p>
      ) : null}
      <div className="grid gap-3 min-[701px]:grid-cols-2">
        {showReason ? textField("keep_reason", "Keep reason", reason, setReason, withheldReason) : null}
        {textField("description", "Description (optional)", description, setDescription, withheldDescription)}
      </div>
      <ul className="grid gap-0.5 text-ink-muted" data-testid="consequences">
        {consequenceLines(column, blocks).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </li>
  );
});
