#!/bin/sh
# Runs as root inside a new network namespace. run.sh starts it. The walk itself runs as the user.
set -eu
here="tests/offline"
wall="$(mktemp -d)"
trap 'rm -rf "$wall"' EXIT

ip link set lo up
# With no route a packet is refused before it can be counted. So there is a second interface, with an
# address and a default route. Its other end is in this namespace too, and the rules below drop every
# packet before it gets there. A route over loopback would do for IPv4, but Linux can turn an IPv6 one
# into a refusal. A veth pair is what Docker uses, so a CI runner has it.
ip link add wall0 type veth peer name wall1
ip link set wall0 addrgenmode none
ip link set wall1 addrgenmode none
ip addr add 198.51.100.1/32 dev wall0
ip link set wall0 up
ip link set wall1 up
ip -6 addr add 2001:db8:ffff::1/128 dev wall0 nodad
ip route add default dev wall0
ip -6 route add default dev wall0
# The kernel's own notices about its new address (ICMPv6 to the link) are no try of a program.
ip6tables -A OUTPUT -p ipv6-icmp -d ff02::/16 -j ACCEPT
# These two only count. If the walk fails, they tell a name lookup from a connection.
iptables -A OUTPUT -p udp ! -d 127.0.0.0/8
ip6tables -A OUTPUT -p udp ! -d ::1/128
iptables -A OUTPUT ! -d 127.0.0.0/8 -j DROP
ip6tables -A OUTPUT ! -d ::1/128 -j DROP

# A lookup must become a packet too. The runner's own lookup service is reached over a unix
# socket, past the namespace, so lookups go by plain DNS to an address kept for documentation.
printf 'nameserver 192.0.2.53\noptions timeout:1 attempts:1\n' >"$wall/resolv.conf"
printf 'passwd: files\ngroup: files\nhosts: files dns\n' >"$wall/nsswitch.conf"
chmod 755 "$wall"
chmod 644 "$wall/resolv.conf" "$wall/nsswitch.conf"
mount --bind "$wall/resolv.conf" /etc/resolv.conf
mount --bind "$wall/nsswitch.conf" /etc/nsswitch.conf

as_user() { setpriv --reuid "$WALK_UID" --regid "$WALK_GID" --init-groups "$@"; }
rules() { iptables -nvxL OUTPUT; ip6tables -nvxL OUTPUT; }
count() { rules | awk '$3 == "DROP" { n += $1 } END { print n + 0 }'; }

for way in v4 v6 lookup resolve unseen; do
  before="$(count)"
  child="$(as_user "$NODE" "$here/reach-out.mjs" "$way")"
  if [ "$(count)" -le "$before" ]; then
    echo "The wall did not count a try to leave this computer ($way). The walk was not run." >&2
    exit 1
  fi
done
# The child nobody waited for is still trying. What it sends must not be counted as the walk's: so it
# has to be gone, and the count has to stay the same for two seconds, before the walk begins.
waited=0
while kill -0 "$child" 2>/dev/null || { still="$(count)"; sleep 2; [ "$(count)" != "$still" ]; }; do
  waited=$((waited + 1))
  if [ "$waited" -gt 20 ]; then
    echo "The control is still trying to leave this computer. The walk was not run." >&2
    exit 1
  fi
  sleep 1
done
echo "The wall is up: five ways to leave this computer were each counted and dropped."

before="$(count)"
code=0
as_user env PREPGATE_WALL=linux "$NODE" node_modules/vitest/vitest.mjs run --project offline --reporter=verbose "$@" || code=$?
tried=$(($(count) - before))
if [ "$tried" != 0 ]; then
  echo "Something tried to reach another host: $tried packets were dropped." >&2
  rules >&2
  exit 1
fi
echo "Nothing tried to reach another host: 0 packets were dropped."
exit "$code"
