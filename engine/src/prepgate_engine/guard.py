# SPDX-License-Identifier: Apache-2.0
"""Process-level guards. Python's own last-resort printing shows exception text.

Three hooks replace it: uncaught exceptions, exceptions in threads, and "unraisable"
ones (`__del__`, atexit callbacks, garbage collection). Each logs the class name only
and counts the failure, so a run that looked fine still exits non-zero.

`exit_process` ends the real CLI process. It waits a bounded time for threads and runs
the atexit callbacks while the hooks are alive, then leaves with `os._exit`. Interpreter shutdown
is skipped on purpose: late finalisers run there, after the hooks are gone.
"""

import atexit
import gc
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from types import TracebackType
from typing import NoReturn

from prepgate_engine.errors import MESSAGES, ErrorCode, exc_type_name
from prepgate_engine.logging_setup import LogEvent, log_event

# How long the process waits, in total, for threads a step left running.
THREAD_JOIN_SECONDS = 3.0

_failures = 0


def failure_count() -> int:
    return _failures


def say_failed(code: ErrorCode, where: str = "", message: str | None = None) -> None:
    """The one line a person sees on stderr. `where` is a step or class name, never text."""
    text = MESSAGES[code] if message is None else message
    try:
        sys.stderr.write(
            "prepgate-engine: failed [" + code.value + "]" + where + ": " + text + "\n"
        )
        sys.stderr.flush()
    except BaseException:
        return


def _note(event: LogEvent, exc_class: type | None) -> None:
    global _failures
    _failures += 1
    try:
        name = exc_type_name(exc_class) if exc_class is not None else "UnknownError"
        log_event(event, level=logging.ERROR, exc_type=name)
    except BaseException:
        return


def _excepthook(
    exc_class: type[BaseException], exc: BaseException, traceback: TracebackType | None
) -> None:
    _note(LogEvent.UNHANDLED_ERROR, exc_class)
    say_failed(ErrorCode.UNEXPECTED_ERROR, " (" + exc_type_name(exc_class) + ")")


def _thread_hook(args: threading.ExceptHookArgs) -> None:
    _note(LogEvent.THREAD_ERROR, args.exc_type)


def _unraisable_hook(unraisable: object) -> None:
    _note(LogEvent.UNRAISABLE_ERROR, getattr(unraisable, "exc_type", None))


def install() -> Callable[[], None]:
    """Install the three hooks. Returns a function that puts the old ones back."""
    previous = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    sys.excepthook = _excepthook
    threading.excepthook = _thread_hook
    sys.unraisablehook = _unraisable_hook

    def restore() -> None:
        sys.excepthook, threading.excepthook, sys.unraisablehook = previous

    return restore


def _join_threads() -> bool:
    """Wait for other non-daemon threads, `THREAD_JOIN_SECONDS` in total. True if all ended."""
    deadline = time.monotonic() + THREAD_JOIN_SECONDS
    others = [
        thread
        for thread in threading.enumerate()
        if thread is not threading.current_thread() and not thread.daemon
    ]
    for thread in others:
        thread.join(max(0.0, deadline - time.monotonic()))
    return not any(thread.is_alive() for thread in others)


def exit_process(code: int) -> NoReturn:
    """Finish the process with `code`, or with 1 if something fails on the way out.

    A success becomes exit 1 when a thread will not end, when a late callback fails, or
    when stdout cannot be flushed, because then the caller never got the result.
    """
    seen = _failures
    all_ended = True
    try:
        all_ended = _join_threads()
        atexit._run_exitfuncs()
        gc.collect()
    except BaseException:
        _note(LogEvent.UNRAISABLE_ERROR, None)
    if not all_ended:
        code = code or 1
        say_failed(ErrorCode.THREADS_STILL_RUNNING)
    elif code == 0 and _failures > seen:
        code = 1
        say_failed(ErrorCode.BACKGROUND_FAILURE)
    try:
        sys.stdout.flush()
    except BaseException:
        if code == 0:
            code = 1
            say_failed(ErrorCode.OUTPUT_LOST)
    try:
        sys.stderr.flush()
    except BaseException:
        code = code or 1
    os._exit(code)
