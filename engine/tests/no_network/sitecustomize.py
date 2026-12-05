# SPDX-License-Identifier: Apache-2.0
"""Test guard. Python loads this file at start-up when its folder is on PYTHONPATH.

It makes every attempt to open a socket or resolve a host fail. It also touches the
file named by PREPGATE_NETWORK_GUARD_MARKER, so a test can prove the guard was loaded
in the very process it checked.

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


socket.socket = _BlockedSocket  # type: ignore[misc]
socket.create_connection = _blocked  # type: ignore[assignment]
socket.getaddrinfo = _blocked  # type: ignore[assignment]
socket.socketpair = _blocked  # type: ignore[assignment]

_marker = os.environ.get("PREPGATE_NETWORK_GUARD_MARKER")
if _marker:
    Path(_marker).touch()
