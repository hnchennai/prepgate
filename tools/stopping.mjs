// Ctrl-C, Ctrl-\, SIGTERM and a closed terminal, in one place. Every one of them asks for the same thing:
// stop what this command started, and nothing else.
import { Stop } from "./common.mjs";

let asked = false;
let act = () => undefined;

export const stopAsked = () => asked;

/** What a stop does from now on. Called at once when a stop was already asked for. */
export function onStop(next) {
  act = next;
  if (asked) act(1);
}

export function listenForStop() {
  let times = 0;
  for (const signal of ["SIGINT", "SIGQUIT", "SIGTERM", "SIGHUP"]) {
    process.on(signal, () => {
      asked = true;
      times += 1;
      act(times);
    });
  }
}

export function stopIfAsked() {
  if (asked) throw new Stop("Stopped. Nothing was started.");
}
