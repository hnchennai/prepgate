/** What the shell may know about the engine. No address, no path: this crosses to the browser. */
export type EngineStatus = { running: true; version: string } | { running: false };

/** The command that starts PrepGate, from its folder: the engine and the web app together. */
export const START_COMMAND = "./prepgate";
