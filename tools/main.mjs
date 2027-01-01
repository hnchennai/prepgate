// `./prepgate <command>`: what each word does, and one place that turns a refusal into a sentence.
import { say, Stop } from "./common.mjs";
import { prepare } from "./prepare.mjs";
import { proof } from "./proof.mjs";
import { start } from "./start.mjs";

const HELP = `./prepgate                 start PrepGate on this laptop (Ctrl-C stops it)
./prepgate prepare         install, build and make the sample files, and start nothing
./prepgate proof           what was planted in a sample, and what the last run found
./prepgate proof <run id>  the same for one run

Ports, when 3000 or 8787 is taken:
./prepgate --port 3001 --engine-port 8788`;

const PORT = /^[1-9][0-9]{0,4}$/;

function portsOf(args) {
  const ports = { web: 3000, engine: 8787 };
  const given = [];
  for (let i = 0; i < args.length; i += 2) {
    const which = { "--port": "web", "--engine-port": "engine" }[args[i]];
    const value = args[i + 1] ?? "";
    if (!which) throw new Stop("That option is not known. See ./prepgate help.");
    if (!PORT.test(value) || Number(value) > 65535) throw new Stop("A port is a whole number from 1 to 65535. See ./prepgate help.");
    ports[which] = Number(value);
    given.push(which);
  }
  if (ports.web === ports.engine) throw new Stop("The web app and the engine need two different ports.");
  return [ports, given];
}

export async function run(args) {
  // A closed terminal or pipe must not end this process before it has stopped what it started.
  process.stdout.on("error", () => undefined);
  process.stderr.on("error", () => undefined);
  try {
    process.exitCode = await command(args);
  } catch (error) {
    // Of an error from the disk only its code is shown: its message holds a path.
    const code = /^E[A-Z]+$/.test(error?.code) ? error.code : null;
    if (!(error instanceof Stop) && code === null) throw error;
    process.stderr.write(`${code === null ? error.message : `PrepGate could not read or write a file it needs (${code}). Check the disk, and who may write in the PrepGate folder and the store, then try again.`}\n`);
    process.exitCode = 1;
  }
}

async function command(args) {
  if (["help", "--help", "-h"].includes(args[0])) {
    say(HELP);
    return 0;
  }
  const [word = "start", ...rest] = args[0]?.startsWith("--") ? ["start", ...args] : args;
  if (word === "start") return start(...portsOf(rest));
  if (word === "prepare" && rest.length === 0) return prepare();
  if (word === "proof" && rest.length <= 1) return proof(rest[0]);
  throw new Stop("That command is not known. See ./prepgate help.");
}
