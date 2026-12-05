# SPDX-License-Identifier: Apache-2.0
"""The pack step: the last step of Apply. It reads bundle files, never the frame.

It runs after `score` and `raw_file`, so it can print the readiness and the fate of the
raw file. The manifest is written after it and covers `evidence_pack.pdf`. The pack prints
what it can know of the manifest before then: the SHA-256 and size of every final bundle
file, and the lineage head when it was drawn.

`prepgate-engine pack --bundle` runs the same code on a finished bundle and, with the same
config, gives the same bytes.
"""

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from prepgate_engine.config import LoadedConfig
from prepgate_engine.context import Phase, RunContext
from prepgate_engine.lineage import LINEAGE_NAME
from prepgate_engine.logging_setup import LogEvent, log_event
from prepgate_engine.pack.build import PACK_STEP, pack_html, read_bundle
from prepgate_engine.pack.config import SECTIONS, load_pack_config
from prepgate_engine.pack.render import render_pdf, stylesheet

PACK_NAME = "evidence_pack.pdf"
OP_WRITTEN = "pack_written"


def build_pack(
    read: Callable[[str], bytes],
    exists: Callable[[str], bool],
    events: list[dict[str, Any]],
    run_versions: Mapping[str, str],
    config: LoadedConfig,
) -> tuple[bytes, int, dict[str, Any]]:
    """The PDF, its page count and the lineage event it was anchored to."""
    pack = load_pack_config(config)
    bundle = read_bundle(read, exists, events, run_versions)
    document, run = pack_html(bundle, pack, stylesheet())
    # The run's own time, as the PDF's dates use: the lineage event the pack is anchored to.
    pdf, pages = render_pdf(document, datetime.fromisoformat(run.anchor["timestamp"]))
    return pdf, pages, run.anchor


class PackStep:
    name = PACK_STEP
    phase = Phase.APPLY

    def run(self, ctx: RunContext) -> RunContext:
        # This run's own writer appended every line, so the log is read as written.
        lines = ctx.storage.read_bytes(LINEAGE_NAME).decode("utf-8").splitlines()
        pdf, pages, anchor = build_pack(
            ctx.storage.read_bytes,
            ctx.storage.exists,
            [json.loads(line) for line in lines],
            ctx.config.config_versions,
            ctx.config,
        )
        ctx.storage.write_bytes(PACK_NAME, pdf)
        ctx.lineage.emit(
            step=self.name,
            operation=OP_WRITTEN,
            parameters={
                "sha256": hashlib.sha256(pdf).hexdigest(),
                "size_bytes": len(pdf),
                "pages": pages,
                "sections": len(SECTIONS),
                "anchor_seq": int(anchor["seq"]),
                "anchor_hash": str(anchor["hash"]),
            },
        )
        log_event(LogEvent.PACK_WRITTEN, level=logging.INFO, pages=pages, size_bytes=len(pdf))
        return ctx
