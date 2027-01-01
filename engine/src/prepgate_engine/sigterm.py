# SPDX-License-Identifier: Apache-2.0
"""SIGTERM as a cancel, and the work it must not cut in half (slice 0b-1, fix round 1).

`docker stop` and the local server's cancel send SIGTERM. While a run's steps run,
`cancellable()` turns it into `Terminated`, the cancel path of Ctrl-C: the run stops as
INTERRUPTED, and a `delete` retention still deletes the raw file.

Some work must finish once it has begun: deleting the raw file and recording that, the
disposal after a failure, and writing the manifest. So:

- `watch()` starts just before the steps. From then on SIGTERM is noted and never ends
  the process by itself. The console script keeps it so until the process exits.
- `cancellable()` covers the steps. A SIGTERM there raises `Terminated`, at once or, if
  one came earlier, on entry.
- `held()` covers work inside a step that must finish, like the raw file's delete. A
  SIGTERM there waits, and is raised when the section ends.

A SIGTERM that comes while an error leaves `cancellable()` or `held()`, in their
`finally`, is noted and not raised there (slice 2b-1). The run's own failure is what the
run reports, with its own code. The two blocks mark it themselves when an error leaves
them: the engine never asks Python for the exception in flight. The mark stays until the
next `checkpoint()`, which the pipeline calls before each step. A cancel noted
meanwhile is raised there, so it still stops the run.

Signal handlers can be set only from the main thread. Elsewhere none of this changes
anything.
"""

import contextlib
import signal
import threading
from collections.abc import Iterator


class Terminated(KeyboardInterrupt):
    """SIGTERM, raised into a run. It carries nothing."""


class _State:
    cancellable = False
    holding = 0
    pending = False
    keep_to_exit = False
    # An error left `cancellable()` or `held()` since the last safe point.
    unwinding = False


_state = _State()


def _main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def _raise_pending() -> None:
    if _state.pending and _state.cancellable and _state.holding == 0 and not _state.unwinding:
        _state.pending = False
        raise Terminated


def _on_sigterm(signum: int, frame: object) -> None:
    _state.pending = True
    _raise_pending()


def checkpoint() -> None:
    """A safe point, between steps. Raise a SIGTERM that was noted and not raised yet."""
    if _main_thread():
        _state.unwinding = False
        _raise_pending()


def keep_to_exit() -> None:
    """The console script: once `watch()` has begun, SIGTERM stays noted until exit."""
    _state.keep_to_exit = True


@contextlib.contextmanager
def watch() -> Iterator[None]:
    """SIGTERM is noted from here on, never fatal by itself."""
    if not _main_thread():
        yield
        return
    _state.pending = False
    _state.unwinding = False
    previous = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        yield
    finally:
        if not _state.keep_to_exit:
            signal.signal(signal.SIGTERM, previous)


@contextlib.contextmanager
def cancellable() -> Iterator[None]:
    """SIGTERM raises `Terminated` in here, except inside `held()`."""
    if not _main_thread():
        yield
        return
    was = _state.cancellable
    _state.cancellable = True
    try:
        _raise_pending()
        yield
    except BaseException:
        # Raising in the `finally` would put INTERRUPTED in place of this error.
        _state.unwinding = True
        raise
    finally:
        _state.cancellable = was


@contextlib.contextmanager
def held() -> Iterator[None]:
    """Work that must finish once begun. A SIGTERM waits until it ends."""
    if not _main_thread():
        yield
        return
    _state.holding += 1
    try:
        yield
    except BaseException:
        _state.unwinding = True
        raise
    finally:
        _state.holding -= 1
    if _state.holding == 0:
        # Work that must finish has finished cleanly: a safe point again, whatever error
        # a step caught before it (fix round 1, N5).
        _state.unwinding = False
    _raise_pending()
