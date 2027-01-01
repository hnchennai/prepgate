/** A run id is 32 lowercase hex characters (uuid4().hex), per the 0b contract. */
const RUN_ID = /^[0-9a-f]{32}$/;

export function isRunId(value: unknown): value is string {
  return typeof value === "string" && RUN_ID.test(value);
}

export function shortRunId(runId: string): string {
  return runId.slice(0, 8);
}
