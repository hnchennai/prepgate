# SPDX-License-Identifier: Apache-2.0
"""Test guard. Python loads this file at start-up when its folder is on PYTHONPATH.

It makes every attempt to open a socket or resolve a host fail. It also touches the
file named by PREPGATE_NETWORK_GUARD_MARKER, so a test can prove the guard was loaded
in the very process it checked.

Listen-only mode (slice 0b-1), when PREPGATE_NETWORK_GUARD_LISTEN_ONLY is 1: the local
server needs one listening socket on 127.0.0.1, so a socket may be made, but it may be
bound to 127.0.0.1 only, it may never connect or send to an address (sendto, sendmsg),
and no host name or address is ever looked up. Everything the server and its jobs could
use to reach another machine still fails.

Limit: this blocks Python's socket module. Native code could still open a socket of
its own. The CI job that runs the image with `--network none` covers that.
"""

import os
import socket
from pathlib import Path


class NetworkBlocked(RuntimeError):
    pass


def _blocked(*args: object, **kwargs: object) -> None:
    raise NetworkBlocked("the network is off in this test")


class _BlockedSocket(socket.socket):
    def __init__(self, *args: object, **kwargs: object) -> None:
        _blocked()


_original_bind = socket.socket.bind


def _loopback_bind_only(self: socket.socket, address: object) -> None:
    if not (isinstance(address, tuple) and address and address[0] == "127.0.0.1"):
        _blocked()
    _original_bind(self, address)  # type: ignore[arg-type]


if os.environ.get("PREPGATE_NETWORK_GUARD_LISTEN_ONLY") == "1":
    socket.socket.bind = _loopback_bind_only  # type: ignore[method-assign]
    socket.socket.connect = _blocked  # type: ignore[method-assign]
    socket.socket.connect_ex = _blocked  # type: ignore[method-assign]
    socket.socket.sendto = _blocked  # type: ignore[method-assign]
    socket.socket.sendmsg = _blocked  # type: ignore[method-assign]
else:
    socket.socket = _BlockedSocket  # type: ignore[misc]
socket.create_connection = _blocked  # type: ignore[assignment]
socket.getaddrinfo = _blocked  # type: ignore[assignment]
socket.gethostbyname = _blocked  # type: ignore[assignment]
socket.gethostbyname_ex = _blocked  # type: ignore[assignment]
socket.gethostbyaddr = _blocked  # type: ignore[assignment]
socket.getnameinfo = _blocked  # type: ignore[assignment]
socket.getfqdn = _blocked  # type: ignore[assignment]
socket.socketpair = _blocked  # type: ignore[assignment]

_marker = os.environ.get("PREPGATE_NETWORK_GUARD_MARKER")
if _marker:
    Path(_marker).touch()
