import { connection } from "next/server";
import { checkEngine } from "@/app/actions";
import { getEngineStatus } from "@/lib/server/engine";
import { EngineStatusView } from "./engine-status-view";

/** Server side: asks the engine for /health at request time. Streams in behind its placeholder. */
export async function EngineStatusLine() {
  await connection();
  const status = await getEngineStatus();
  return <EngineStatusView initial={status} check={checkEngine} />;
}

export function EngineStatusPlaceholder() {
  return (
    <div className="flex min-h-9 items-center" aria-hidden="true" data-testid="engine-status-placeholder">
      <div className="h-3.5 w-56 rounded-sm bg-placeholder" />
    </div>
  );
}
