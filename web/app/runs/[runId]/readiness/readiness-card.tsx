import { CircleCheck, CircleX } from "lucide-react";
import Link from "next/link";
import { VerdictLabel } from "@/components/verdict-label";
import { formatShare } from "@/lib/format";
import { checkRowAnchor, type ChecksAnchors } from "@/lib/check-anchors";
import type { Gate, GateColumn, Result, Warning } from "@/lib/readiness-view";
import {
  columnNote,
  dimensionsWords,
  exportMarkHeadWords,
  exportMarkWords,
  factLines,
  fixReasons,
  gateReasonWords,
  hitsWords,
  leftOutOfScoreWords,
  listWords,
  measureWords,
  NEEDS_STALE,
  pointsWords,
  reasonShortWords,
  type ReasonLine,
  restsOnWords,
  scoreWords,
  shortSha,
  warningWords,
} from "@/lib/readiness-words";

// One readiness card per use case (DESIGN.md section 4): the verdict word first with one line on
// why, then the gates, then the score, then why Ready with fixes or the warnings, then "Cannot
// tell from this file", and the config that scored it at the foot. Server rendered, no client
// code: the rest of a long list opens with a native <details>.

/** Lost points shown before "Show more" (D70). The largest losses come first. */
export const LOST_POINTS_SHOWN = 5;
/** Columns a gate or a warning lists before "Show more". */
export const COLUMNS_SHOWN = 8;

export interface CardContext {
  runId: string;
  /** Column names by position, from bundle/columns.json (D54). */
  names: Readonly<Record<number, string>>;
  roleLabel: (role: string) => string;
  /** Check names by id, from the check catalogue. */
  checkNames: Readonly<Record<string, string>>;
  /**
   * Gate id to its "what it needs" line (D69), from the config that scored this card. Null when the
   * config changed since the run: then no line is shown (fix round 1 item 1).
   */
  needs: ReadonlyMap<string, string> | null;
  /** Positions detection gave a direct identifier class (columns.json). */
  identifiers: ReadonlySet<number>;
  /** The checks page's row anchors (D70), worked out as that page works them out. */
  anchors: ChecksAnchors;
}

/** A column named by the file: the safe name in mono (D54). Never put in a URL. */
function ColumnName({ position, names }: { position: number | null; names: CardContext["names"] }) {
  if (position === null) return <span>A column</span>;
  const name = names[position];
  return name === undefined ? <span>Column {position}</span> : <span className="font-mono text-mono">{name}</span>;
}

const checkHref = (ctx: CardContext, checkId: string, position: number | null) => `/runs/${ctx.runId}/checks#${checkRowAnchor(ctx.anchors, checkId, position)}`;

/** A check by its id in mono and its name, both inside the link. */
function CheckLink({ ctx, checkId, position = null }: { ctx: CardContext; checkId: string; position?: number | null }) {
  const name = ctx.checkNames[checkId];
  return (
    <Link href={checkHref(ctx, checkId, position)} className="underline underline-offset-2" data-testid="check-link">
      <span className="font-mono text-mono">{checkId}</span>
      {name ? ` ${name}` : null}
    </Link>
  );
}

/** The first few items, then the rest behind a native disclosure. */
function ShowSome<T>({
  items,
  shown,
  more,
  render,
}: {
  items: readonly T[];
  shown: number;
  more: (n: number) => string;
  render: (item: T, i: number) => React.ReactNode;
}) {
  return (
    <>
      {items.slice(0, shown).map(render)}
      {items.length > shown ? (
        <li>
          <details>
            <summary className="cursor-pointer text-accent">{more(items.length - shown)}</summary>
            <ul className="mt-1 grid gap-1">{items.slice(shown).map((item, i) => render(item, i + shown))}</ul>
          </details>
        </li>
      ) : null}
    </>
  );
}

const moreColumns = (n: number) => `Show ${n} more ${n === 1 ? "column" : "columns"}`;

function GateItem({ gate, ctx }: { gate: Gate; ctx: CardContext }) {
  const needs = ctx.needs?.get(gate.id);
  const restsOn = restsOnWords(gate);
  const facts = factLines(gate, ctx.roleLabel);
  const single = gate.columns.length === 1 ? gate.columns[0]!.position : null;
  const keptWithReason = gate.detail.hitsKeptWithReason;
  return (
    <li className="grid gap-1 border-b border-rule py-3 last:border-b-0" data-testid="gate" data-gate={gate.id} data-met={gate.met}>
      <p className="flex items-start gap-2 font-medium">
        {gate.met ? (
          <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-pass" />
        ) : (
          <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-fail" />
        )}
        <span>
          <span className={gate.met ? "text-pass" : "text-fail"}>{gate.met ? "Met" : "Not met"}</span>
          <span className="text-ink">: {gate.name}</span>
        </span>
      </p>
      <div className="grid gap-1 pl-6">
        {!gate.met && needs ? (
          <p data-testid="gate-needs">
            <span className="font-medium">What it needs:</span> {needs}
          </p>
        ) : null}
        <p className="tabular-nums" data-testid="gate-measure">
          {measureWords(gate)}
        </p>
        {/* Round 2 item 4: on the identifier gate the "Failing: ..." line names each case, so the generic reason is not repeated. */}
        {gate.met || (gate.kind === "direct_identifiers_masked" && gate.columns.length > 0) ? null : <p className="text-ink-muted">{gateReasonWords(gate.reason)}</p>}
        {gate.columns.length > 0 ? (
          <ul className="grid gap-1" data-testid="gate-columns">
            <ShowSome
              items={gate.columns}
              shown={COLUMNS_SHOWN}
              more={moreColumns}
              render={(column: GateColumn, i) => (
                <li key={`${column.position ?? "x"}-${i}`} className="tabular-nums">
                  <ColumnName position={column.position} names={ctx.names} />
                  <ColumnNote note={columnNote(gate, column, ctx.roleLabel, column.position !== null && ctx.identifiers.has(column.position))} />
                </li>
              )}
            />
          </ul>
        ) : null}
        {keptWithReason.length > 0 ? (
          <div className="grid gap-1">
            <p className="text-ink-muted">Kept with a reason. Their look-alike matches are named, and the gate holds:</p>
            <ul className="grid gap-1">
              {keptWithReason.map((column, i) => (
                <li key={`${column.position ?? "x"}-${i}`} className="tabular-nums">
                  <ColumnName position={column.position} names={ctx.names} />
                  <span className="text-ink-muted">: {hitsWords(column.hitsByClass)} look-alike matches, kept.</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {facts.map((line, i) => (
          <p key={i} className="text-ink-muted tabular-nums">
            {line}
          </p>
        ))}
        {restsOn ? <p className="text-caption text-ink-muted">{restsOn}</p> : null}
        {gate.checkIds.length > 0 ? (
          <p className="text-caption text-ink-muted">
            {gate.checkIds.length === 1 ? "Check: " : "Checks: "}
            {gate.checkIds.map((id, i) => (
              <span key={id}>
                {i > 0 ? ", " : null}
                <CheckLink ctx={ctx} checkId={id} position={i === 0 ? single : null} />
              </span>
            ))}
          </p>
        ) : null}
      </div>
    </li>
  );
}

function ColumnNote({ note }: { note: string }) {
  return note ? <span className="text-ink-muted">: {note}</span> : null;
}

function WarningItem({ warning, ctx }: { warning: Warning; ctx: CardContext }) {
  return (
    <li className="grid gap-1" data-testid="warning" data-warning={warning.id}>
      <p className="tabular-nums">
        {warning.checkIds.map((id) => (
          <span key={id}>
            <CheckLink ctx={ctx} checkId={id} />:{" "}
          </span>
        ))}
        {warningWords(warning)}
      </p>
      {warning.positions.length > 0 ? (
        <ul className="grid gap-1 pl-4">
          <ShowSome
            items={warning.positions}
            shown={COLUMNS_SHOWN}
            more={moreColumns}
            render={(position, i) => (
              <li key={`${position ?? "x"}-${i}`}>
                <ColumnName position={position} names={ctx.names} />
              </li>
            )}
          />
        </ul>
      ) : null}
    </li>
  );
}

function LostRow({
  ctx,
  checkId,
  before,
  after,
  points,
}: {
  ctx: CardContext;
  checkId: string;
  before: number | undefined;
  after: number | undefined;
  points: number;
}) {
  return (
    <tr className="h-10 border-b border-rule last:border-b-0" data-testid="lost-point" data-check={checkId}>
      <th scope="row" className="px-3 text-left font-normal">
        <CheckLink ctx={ctx} checkId={checkId} />
      </th>
      <td className="px-3 text-right tabular-nums">{before === undefined ? <span className="text-ink-muted">Not scored</span> : formatShare(before)}</td>
      <td className="px-3 text-right tabular-nums">{after === undefined ? <span className="text-ink-muted">Not scored</span> : formatShare(after)}</td>
      <td className="px-3 text-right tabular-nums">{pointsWords(points)}</td>
    </tr>
  );
}

function LostTable({
  ctx,
  rows,
  caption,
}: {
  ctx: CardContext;
  rows: { checkId: string; before?: number; after?: number; points: number }[];
  caption: string;
}) {
  return (
    // Wider than a phone, so it scrolls sideways: a place with a name, that the keyboard can reach.
    <div role="region" aria-label={caption} tabIndex={0} className="overflow-x-auto">
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-rule text-caption text-ink-muted">
            <th scope="col" className="px-3 py-2 font-medium">
              Check
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              Pass share before Apply
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              After Apply
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              Points lost
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <LostRow key={row.checkId} ctx={ctx} checkId={row.checkId} before={row.before} after={row.after} points={row.points} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Score({ result, ctx }: { result: Result; ctx: CardContext }) {
  const { before, after, readyMinScore } = result.score;
  const beforeShare = new Map(before.checks.map((c) => [c.checkId, c.passShare]));
  const afterShare = new Map(after.checks.map((c) => [c.checkId, c.passShare]));
  // D70: sorted by points lost after Apply, the largest first. Ties by check id.
  const rows = [...after.lostPoints]
    .sort((a, b) => b.points - a.points || a.checkId.localeCompare(b.checkId))
    .map((l) => ({
      checkId: l.checkId,
      before: beforeShare.get(l.checkId),
      after: afterShare.get(l.checkId),
      points: l.points,
    }));
  const leftOut = leftOutOfScoreWords(after);
  return (
    <section className="grid gap-2" data-testid="score">
      <h3 className="font-medium">Score</h3>
      <p className="tabular-nums" data-testid="score-after">
        {after.score === null ? (
          "The score after Apply could not be measured: no weighted check could be counted."
        ) : (
          <>
            <span className="text-section">{scoreWords(after.score)}</span> after Apply, out of 100.
          </>
        )}{" "}
        <span className="text-ink-muted" data-testid="score-before">
          {before.score === null ? "Before Apply it could not be measured." : `Before Apply ${scoreWords(before.score)}.`}
        </span>
      </p>
      <p className="text-caption text-ink-muted tabular-nums">
        The ready line is {readyMinScore}. Gates decide the verdict first: a gate not met gives Not ready at any score.
      </p>
      {leftOut ? <p className="text-caption text-ink-muted tabular-nums">{leftOut}</p> : null}
      {rows.length === 0 ? (
        <p className="text-ink-muted">No check lost points after Apply.</p>
      ) : (
        <div className="grid gap-2" data-testid="lost-points">
          <p className="text-ink-muted">Checks that lost points, the largest loss first. Each opens its row on the checks page.</p>
          <LostTable ctx={ctx} rows={rows.slice(0, LOST_POINTS_SHOWN)} caption={`Checks that lost points, ${result.title}`} />
          {rows.length > LOST_POINTS_SHOWN ? (
            <details>
              <summary className="cursor-pointer text-accent">
                Show {rows.length - LOST_POINTS_SHOWN} more {rows.length - LOST_POINTS_SHOWN === 1 ? "check" : "checks"} that lost points
              </summary>
              <LostTable ctx={ctx} rows={rows.slice(LOST_POINTS_SHOWN)} caption={`More checks that lost points, ${result.title}`} />
            </details>
          ) : null}
        </div>
      )}
    </section>
  );
}

/**
 * One line under the verdict word on why (item 9, round 2 items 2 and 3): the failed gates, the
 * first by name; or the reasons for Ready with fixes, named in a few words, with a link down.
 */
function VerdictWhy({ result, reasons }: { result: Result; reasons: readonly ReasonLine[] }) {
  if (result.verdict === "not_ready") {
    const failed = result.gates.filter((g) => !g.met);
    if (failed.length === 0) return null;
    return (
      <p data-testid="verdict-why">{failed.length === 1 ? `First failed gate: ${failed[0]!.name}.` : `${failed.length} gates not met. First: ${failed[0]!.name}.`}</p>
    );
  }
  if (result.verdict === "ready_with_fixes" && reasons.length > 0) {
    const allWarnings = reasons.every((r) => r.kind === "warning");
    const noun = allWarnings ? ["warning", "warnings"] : ["reason", "reasons"];
    return (
      <p data-testid="verdict-why">
        <a href={`#why-${result.useCase}`} className="underline underline-offset-2">
          {reasons.length} {reasons.length === 1 ? noun[0] : noun[1]}
        </a>
        : {listWords(reasons.map(reasonShortWords))}. Details below the score.
      </p>
    );
  }
  return null;
}

export function ReadinessCard({ result, ctx }: { result: Result; ctx: CardContext }) {
  const reasons = result.verdict === "ready_with_fixes" ? fixReasons(result) : [];
  const dimensions = dimensionsWords(result.dimensionsCannotTell);
  const headingId = `readiness-${result.useCase}`;
  const whyId = `why-${result.useCase}`;
  const needsStale = ctx.needs === null && result.gates.some((g) => !g.met);
  return (
    <section
      aria-labelledby={headingId}
      className="grid gap-5 rounded-lg border border-rule bg-surface p-6"
      data-testid="readiness-card"
      data-use-case={result.useCase}
    >
      <header className="grid gap-1">
        <h2 id={headingId} className="text-section">
          {result.title}
        </h2>
        <p className="text-lead font-medium">
          <VerdictLabel verdict={result.verdict} iconClassName="size-5" />
        </p>
        <VerdictWhy result={result} reasons={reasons} />
        {result.exportMark ? (
          <p className="font-medium" data-testid="verdict-mark">
            {exportMarkHeadWords(result.exportMark)}
          </p>
        ) : null}
      </header>

      <section className="grid gap-1" data-testid="gates">
        <h3 className="font-medium">Gates</h3>
        {needsStale ? (
          <p className="text-ink-muted" data-testid="needs-stale">
            {NEEDS_STALE}
          </p>
        ) : null}
        <ol className="grid">
          {result.gates.map((gate) => (
            <GateItem key={gate.id} gate={gate} ctx={ctx} />
          ))}
        </ol>
      </section>

      <Score result={result} ctx={ctx} />

      {reasons.length > 0 ? (
        <section id={whyId} className="grid scroll-mt-4 gap-2" data-testid="fix-reasons">
          <h3 className="font-medium">Why Ready with fixes</h3>
          <ul className="grid gap-2">
            {reasons.map((line, i) =>
              line.kind === "text" ? (
                <li key={i} className="tabular-nums">
                  {line.text}
                </li>
              ) : (
                <WarningItem key={i} warning={line.warning} ctx={ctx} />
              ),
            )}
          </ul>
        </section>
      ) : result.verdict === "not_ready" && result.warnings.length > 0 ? (
        <section id={whyId} className="grid scroll-mt-4 gap-2" data-testid="warnings">
          <h3 className="font-medium">Warnings</h3>
          <ul className="grid gap-2">
            {result.warnings.map((warning, i) => (
              <WarningItem key={i} warning={warning} ctx={ctx} />
            ))}
          </ul>
        </section>
      ) : null}

      <section className="grid gap-2" data-testid="cannot-tell">
        <h3 className="font-medium">Cannot tell from this file</h3>
        <ul className="grid list-disc gap-1 pl-5">
          {result.cannotTell.map((item) => (
            <li key={item.id}>{item.text}</li>
          ))}
          {dimensions ? <li data-testid="cannot-tell-dimensions">{dimensions}</li> : null}
        </ul>
        {result.exportMark ? (
          <p className="font-medium" data-testid="export-mark">
            {exportMarkWords(result.exportMark)}
          </p>
        ) : null}
      </section>

      <footer className="border-t border-rule pt-3 text-caption text-ink-muted" data-testid="card-config">
        Scored with <span className="font-mono text-mono">{result.config.file}</span>, version <span className="font-mono text-mono">{result.config.version}</span>,
        SHA-256{" "}
        <span className="font-mono text-mono" title={result.config.sha256}>
          {shortSha(result.config.sha256)}
        </span>
      </footer>
    </section>
  );
}
