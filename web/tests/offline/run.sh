#!/bin/sh
# Walks PrepGate from upload to delete with the network off (spec AC 28). Only this computer can be
# reached. The walk fails when anything tries to reach another host, name lookups included.
#
#   pnpm test:offline        from web/, after ./prepgate prepare
#
# A Mac: sandbox-exec ends the program that tries, and the Mac's log keeps the try. Linux: a network namespace of its own,
# where every packet for another address is counted. That part needs sudo, as CI has.
set -eu
cd "$(dirname "$0")/../.."
here="tests/offline"
node="$(command -v node)"

case "$(uname -s)" in
Darwin)
  # Each part has a word of its own, so a try in the log is known to be from that part of this run.
  wall="$(mktemp -d)"
  trap 'rm -rf "$wall"' EXIT
  word="prepgate-wall-$$-$(date +%s)"
  for part in unseen up walk after; do sed "s/@WORD@/$word-$part/" "$here/mac.sb" >"$wall/$part.sb"; done
  # Older Macs write the report as sandboxd, macOS 27 as the kernel. Our own "log show" also holds the word, so name them.
  tries() { /usr/bin/log show --last "$2" --style compact --predicate "(process == \"sandboxd\" OR process == \"kernel\") AND eventMessage CONTAINS \"$word-$1\"" | grep -o 'Sandbox: .*' || true; }
  # Tries to leave until the log holds it. A Mac drops reports when many come at once, so it tries again,
  # and leaves more time each time: about two minutes in all. A try that is never seen ends the check.
  in_the_log() {
    for looks in 4 6 8 12 16 20 24; do
      sandbox-exec -f "$wall/$1.sb" "$node" "$here/reach-out.mjs" "$2" >/dev/null 2>&1 || true
      while [ "$looks" -gt 0 ]; do
        [ -n "$(tries "$1" 5m)" ] && return 0
        sleep 1
        looks=$((looks - 1))
      done
    done
    return 1
  }

  # A program that nobody waits for: only the log can show that it was stopped.
  if ! in_the_log unseen unseen; then
    echo "The Mac's log does not show a try to leave it. The walk was not run." >&2
    exit 1
  fi
  for way in v4 v6 lookup resolve; do
    code=0
    sandbox-exec -f "$wall/up.sb" "$node" "$here/reach-out.mjs" "$way" 2>/dev/null || code=$?
    if [ "$code" != 137 ]; then
      echo "The wall let a program try to leave this Mac ($way). The walk was not run." >&2
      exit 1
    fi
  done
  echo "The wall is up: four ways to leave this Mac were each stopped, and the Mac's log shows a try nobody waited for."

  code=0
  began="$(date +%s)"
  sandbox-exec -f "$wall/walk.sb" env PREPGATE_WALL=mac "$node" node_modules/vitest/vitest.mjs run --project offline --reporter=verbose "$@" || code=$?
  # One more try, after the walk. Once the log shows it, the log is past the end of the walk.
  if ! in_the_log after v4; then
    echo "The Mac's log did not catch up, so what the walk tried is not known." >&2
    exit 1
  fi
  tried="$(tries walk "$(($(date +%s) - began + 60))s")"
  if [ -n "$tried" ]; then
    echo "Something tried to reach another host:" >&2
    echo "$tried" >&2
    exit 1
  fi
  echo "Nothing tried to reach another host: the Mac's log shows no try."
  exit "$code"
  ;;
Linux)
  exec sudo env "PATH=$PATH" "HOME=$HOME" "CI=${CI:-}" "NODE=$node" "WALK_UID=$(id -u)" "WALK_GID=$(id -g)" \
    unshare --net --mount sh "$here/linux.sh" "$@"
  ;;
*)
  echo "This check runs on a Mac or on Linux." >&2
  exit 1
  ;;
esac
