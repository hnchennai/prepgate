# SPDX-License-Identifier: Apache-2.0
"""`prepgate-engine serve` that dies, as in a power cut, at one named point of a run's
delete. Not a test file (slice 5b, criterion 11, AC 29).

DELETE_CRASH_AT is `<function>:<before|after>:<n>`: the process ends with `os._exit`
before or after the n-th call of that function of `prepgate_engine.run_delete`, or of
`os.unlink` for a cut in the middle of removing the tree, or of the runner's
`_dispose_raw` and `_record_deletion`, or of the storage adapter's `unlink_exact`. For
fix round 1 also `record_replace` (the rename inside a write of a delete record) and
`pending_replace` (the one inside the write of the pending deletion). Nothing is
flushed, no `finally` runs.
"""

import os
import sys

from prepgate_engine import cli, run_delete, serve
from prepgate_engine.storage import LocalFolderStorage

OWNERS: dict[str, object] = {
    "unlink": os,
    "record_replace": os,
    "pending_replace": os,
    "_dispose_raw": serve.JobRunner,
    "_record_deletion": serve.JobRunner,
    "unlink_exact": LocalFolderStorage,
}
# The renames counted: those onto a name of this shape.
REPLACED = {"record_replace": "/deleted-runs/", "pending_replace": "/raw_deletion_pending.json"}


def install(point: str) -> None:
    name, side, number = point.split(":")
    owner = OWNERS.get(name, run_delete)
    wanted = REPLACED.get(name)
    name = "replace" if wanted else name
    real = getattr(owner, name)
    calls = [0]

    def cut(*args: object, **options: object) -> object:
        if wanted and wanted not in str(args[1]):
            return real(*args, **options)
        calls[0] += 1
        now = calls[0] == int(number)
        if now and side == "before":
            os._exit(9)
        result = real(*args, **options)
        if now:
            os._exit(9)
        return result

    if name == "unlink":
        # Only the unlinks of the tree's removal, not the storage adapter's own.
        remove = run_delete.remove_tree

        def removing(folder: object) -> object:
            os.unlink = cut
            return remove(folder)  # type: ignore[arg-type]

        run_delete.remove_tree = removing  # type: ignore[assignment]
    else:
        setattr(owner, name, cut)


if __name__ == "__main__":
    install(os.environ["DELETE_CRASH_AT"])
    sys.exit(cli.main(sys.argv[1:]))
