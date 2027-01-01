// The control for the wall: tries to leave this computer, in the way named. 192.0.2.1 and
// 2001:db8::1 are addresses kept for documentation, and .invalid names never exist, so nothing is
// reached even with no wall.
import { spawn } from "node:child_process";
import dns from "node:dns";
import net from "node:net";

const connect = (host) => {
  const socket = net.connect({ host, port: 443 });
  socket.once("error", () => process.exit(0));
};
const ways = {
  v4: () => connect("192.0.2.1"),
  v6: () => connect("2001:db8::1"),
  lookup: () => dns.lookup("prepgate-wall.invalid", () => process.exit(0)),
  // A child of its own session that tries, while this one does not look and ends well. It says the
  // child's number, as the child lives on: Linux sends its packet again each second until it ends.
  unseen: () => {
    const child = spawn(process.execPath, [process.argv[1], "v4"], { detached: true, stdio: "ignore" });
    child.unref();
    console.log(child.pid);
    setTimeout(() => process.exit(0), 1_500);
  },
  resolve: () => dns.resolve4("prepgate-wall.invalid", () => process.exit(0)),
};
setTimeout(() => process.exit(0), 3_000);
ways[process.argv[2]]();
