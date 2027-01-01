import { cpus } from "node:os";
import type { Timing } from "./try-it";

// Whether this machine had other work while the walk was timed (fix round 2, item 6). The load average
// did not say: Apply took twice its time while the load was below the number of processors. So the
// processors' own clocks are read: for half a second when PrepGate has nothing to do, and over each job.

type Clocks = readonly { times: { user: number; nice: number; sys: number; idle: number; irq: number } }[];

/** How many processors were at work between two readings, on average. */
export function atWork(before: Clocks, after: Clocks): number {
  let busy = 0;
  let all = 0;
  after.forEach(({ times }, i) => {
    const from = before[i]!.times;
    const idle = times.idle - from.idle;
    const total = times.user + times.nice + times.sys + times.irq + times.idle - (from.user + from.nice + from.sys + from.irq + from.idle);
    all += total;
    busy += total - idle;
  });
  return all === 0 ? after.length : (busy / all) * after.length;
}

export interface Readings {
  /** Processors at work while PrepGate had nothing to do, before and after the jobs. */
  idle: readonly number[];
  /** Processors at work while a job was timed, PrepGate's own included. */
  during: readonly number[];
  processors: number;
  ci: boolean;
}

/** More processors at work than PrepGate and the walk use themselves: 4.9 of 10 at most, measured on a quiet Mac. */
export const OWN = 6.5;

export const isQuiet = ({ idle, during, processors, ci }: Readings) => !ci && idle.every((n) => n < processors * 0.15) && during.every((n) => n < OWN);

/** The shares of the measured time the document may say. Other work only ever makes a job longer, so on a
 * busy machine a short time in the document proves nothing. A time far too long is wrong on any machine. */
export const rangeFor = (readings: Readings): Pick<Timing, "from" | "to"> => ({ from: isQuiet(readings) ? 0.5 : 0, to: 3 });

/** Processors at work over half a second from now. */
export async function lookNow(): Promise<number> {
  const before = cpus();
  await new Promise((r) => setTimeout(r, 500));
  return atWork(before, cpus());
}
