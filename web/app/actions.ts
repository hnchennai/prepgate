"use server";

import type { EngineStatus } from "@/lib/engine-status";
import { getEngineStatus } from "@/lib/server/engine";

/** "Check again" on the engine status line. Returns the status only, never the address. */
export async function checkEngine(): Promise<EngineStatus> {
  return getEngineStatus();
}
