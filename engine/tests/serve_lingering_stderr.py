# SPDX-License-Identifier: Apache-2.0
"""A stderr that lingers inside its first `step_started` write. Not a test file.

A job's child is ready, for the server, once it has read the child's first
`step_started` line. A cancel held until then is sent at once, and on a busy machine it
can land while the child is still inside the write of that line: the bytes are in the
pipe, but the buffered writer has not returned and holds its lock. This makes that
window wide and certain. The line is written to fd 2 at once, then the write waits
`LINGER` seconds, lock held, so the cancel lands inside it.
"""

import io
import os
import sys
import time

LINGER = 1.5


class _Lingering(io.RawIOBase):
    def __init__(self) -> None:
        self.lingered = False

    def writable(self) -> bool:
        return True

    def write(self, data: bytes) -> int:  # type: ignore[override]
        chunk = bytes(data)  # the buffered writer hands over a memoryview
        view = memoryview(chunk)
        while view:
            view = view[os.write(2, view) :]
        if not self.lingered and b'"step_started"' in chunk:
            self.lingered = True
            time.sleep(LINGER)
        return len(data)


def install() -> None:
    sys.stderr = io.TextIOWrapper(
        io.BufferedWriter(_Lingering()), encoding="utf-8", line_buffering=True
    )
