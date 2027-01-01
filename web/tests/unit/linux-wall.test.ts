import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { read, WEB } from "../helpers/source";

// Slice 6, fix round 2, item 11: the Linux wall (tests/offline/linux.sh) has not run on Linux yet. This
// runs the script itself with stand-ins for what Linux has: `ip`, `iptables`, `mount`, `setpriv`, and a
// "node" that sends a packet by adding a line to a file. So it holds the script's own logic: what it
// counts, when it starts to count, and when it refuses. It cannot show that Linux drops a packet.

let dir: string;
let bin: string;
beforeEach(() => {
  dir = mkdtempSync(path.join(tmpdir(), "prepgate-wall-test-"));
  bin = path.join(dir, "bin");
  mkdirSync(bin);
  mkdirSync(path.join(dir, "made"));
  writeFileSync(path.join(dir, "packets"), "");
  for (const name of ["ip", "mount"]) program(name, "exit 0");
  program("mktemp", 'exec /usr/bin/mktemp -d "$DIR/made/XXXXXX"');
  program("iptables", '[ "$1" = -A ] && exit 0\necho "Chain OUTPUT (policy ACCEPT 0 packets, 0 bytes)"\necho "    pkts      bytes target     prot opt in     out     source               destination"\necho "$(wc -l <"$DIR/packets") 60 DROP 6 -- * * 0.0.0.0/0 !127.0.0.0/8"');
  program("ip6tables", '[ "$1" = -A ] && exit 0\necho "9 60 ACCEPT 58 -- * * ::/0 ff02::/16"\necho "0 0 DROP 0 -- * * ::/0 !::1"');
  program("setpriv", 'while [ "${1#--}" != "$1" ]; do case "$1" in --init-groups) shift ;; *) shift 2 ;; esac; done\nexec "$@"');
  // One packet at once. The child nobody waits for sends again after a second, and once more, as Linux does.
  program("node", `case "$*" in
*reach-out.mjs*unseen) (sleep 0.4; echo p >>"$DIR/packets"; sleep 1.2; echo p >>"$DIR/packets"; while [ -n "$ENDLESS" ] && [ -d "$DIR" ]; do sleep 0.2; done) >/dev/null 2>&1 & echo p >>"$DIR/packets"; echo $! ;;
*reach-out.mjs*) [ "$SILENT" = "\${2}" ] || echo p >>"$DIR/packets" ;;
*vitest*) env >"$DIR/walked"; [ -z "$TRIES" ] || echo p >>"$DIR/packets"; sleep 2; exit "\${WALK_CODE:-0}" ;;
esac`);
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

function program(name: string, body: string) {
  writeFileSync(path.join(bin, name), `#!/bin/sh\n${body}\n`);
  chmodSync(path.join(bin, name), 0o755);
}
const wall = (env: Record<string, string> = {}) => {
  // On a Mac, dash is what `sh` is on the CI runner.
  const shell = existsSync("/bin/dash") ? "/bin/dash" : "/bin/sh";
  const { status, stdout, stderr } = spawnSync(shell, ["tests/offline/linux.sh"], { cwd: WEB, encoding: "utf8", timeout: 50_000, env: { PATH: `${bin}:/usr/bin:/bin`, NODE: path.join(bin, "node"), DIR: dir, WALK_UID: "1", WALK_GID: "1", ...env } as unknown as NodeJS.ProcessEnv });
  expect(readdirSync(path.join(dir, "made")), "what the script made is gone").toEqual([]);
  return { code: status, out: stdout + stderr, walked: existsSync(path.join(dir, "walked")) };
};

describe("the Linux wall", { timeout: 60_000 }, () => {
  it("a clean walk passes: what the control sends late is not counted as the walk's", () => {
    const { code, out, walked } = wall();
    expect(out).toContain("Nothing tried to reach another host: 0 packets were dropped.");
    expect([code, walked]).toEqual([0, true]);
    // All that the control sent was before the walk.
    expect(readFileSync(path.join(dir, "packets"), "utf8").split("\n").length - 1).toBe(7);
  });

  it("one packet of the walk fails it, and says over what it went", () => {
    const { code, out } = wall({ TRIES: "1" });
    expect(code).toBe(1);
    expect(out).toContain("Something tried to reach another host: 1 packets were dropped.");
    expect(out).toContain("DROP 6 -- * * 0.0.0.0/0 !127.0.0.0/8");
  });

  it("the walk's own failure is its exit code", () => {
    expect(wall({ WALK_CODE: "3" }).code).toBe(3);
  });

  it.each(["v4", "v6", "lookup", "resolve"])("a try that is not counted (%s) stops it before the walk", (way) => {
    const { code, out, walked } = wall({ SILENT: way });
    expect(out).toContain(`did not count a try to leave this computer (${way})`);
    expect([code, walked]).toEqual([1, false]);
  });

  it("a control that does not end stops it before the walk", () => {
    const { code, out, walked } = wall({ ENDLESS: "1" });
    expect(out).toContain("still trying");
    expect([code, walked]).toEqual([1, false]);
  });
});

it("the walk is told that it runs on CI: sudo gives a program none of the caller's variables", () => {
  const run = read(path.join(WEB, "tests", "offline", "run.sh"));
  expect(/exec sudo env ([\s\S]*?)unshare/.exec(run)![1]).toContain('"CI=${CI:-}"');
});
