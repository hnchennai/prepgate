# SPDX-License-Identifier: Apache-2.0
"""The cell-level text scanner: spans of pattern-class IDs inside one piece of text.

It runs on free-text and mixed candidate cells only, and on header cells. Polars has
already marked the candidates, so no whole column passes through Python.

A span is (start, end, class), in Unicode code points, start inclusive, end exclusive.
Spans never overlap. Nothing here keeps or prints the text.
"""

import re
from dataclasses import dataclass
from typing import Protocol

from prepgate_engine.pii.config import Recognisers, python_pattern
from prepgate_engine.pii.validators import digits_only, verhoeff_valid

_SOLID_91_MOBILE = re.compile(r"91[6-9][0-9]{9}")
SPAN_GROUP = "id"


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    pii_class: str


class TextScanner(Protocol):
    name: str

    def scan(self, text: str) -> list[Span]: ...

    def too_costly(self, text: str) -> bool: ...


class NativeScanner:
    """Python `re` over the patterns of `recognisers.yaml`, with the same validators."""

    def __init__(self, recognisers: Recognisers) -> None:
        self.name = recognisers.scanner
        self._patterns = {
            class_id: python_pattern(recognisers.of(class_id).text or "")
            for class_id in recognisers.scan_classes
        }
        self._validators = {
            class_id: recognisers.of(class_id).validator for class_id in recognisers.scan_classes
        }
        self._rank = {name: place for place, name in enumerate(recognisers.scan_priority)}
        self._local_max = recognisers.email_local_max
        self._domain_max = recognisers.email_domain_max
        self._max_chars = recognisers.max_cell_chars
        self._max_at_signs = recognisers.max_at_signs

    def _email(self, text: str) -> list[tuple[int, int]]:
        """Emails, found from each `@` in a bounded window: a fixed amount of work per `@`.

        The window only decides whether there is an email at this `@`. The span then
        runs back to the white space before the token, however long the local part is
        and whatever characters it holds: part of an address left unmasked is a leak
        (fix round 1, S4).
        """
        pattern = self._patterns["email"]
        found: list[tuple[int, int]] = []
        covered = 0
        at = text.find("@")
        while at != -1:
            if at >= covered:
                low = max(0, at - self._local_max)
                # The window is cut out as its own piece of text, so the pattern's word
                # break holds at its first character. A local part longer than the
                # window has no break inside it, and got no span at all (fix round 2, R3).
                window = text[low : at + 1 + self._domain_max]
                position = 0
                while position <= at - low:
                    match = pattern.search(window, position)
                    if match is None or match.start() > at - low:
                        break
                    if match.end() > at - low:
                        start = low + match.start()
                        while start > 0 and not text[start - 1].isspace():
                            start -= 1
                        found.append((start, low + match.end()))
                        covered = low + match.end()
                        break
                    position = match.end()
            at = text.find("@", at + 1)
        return found

    def too_costly(self, text: str) -> bool:
        """True for a cell the scanner does not start on: too long, or too many `@`."""
        return len(text) > self._max_chars or text.count("@") > self._max_at_signs

    def _candidates(self, text: str) -> list[tuple[int, int, str, int]]:
        """(start, end, class, rank) for every validated match of every class."""
        out: list[tuple[int, int, str, int]] = []
        for class_id, pattern in self._patterns.items():
            if class_id == "email":
                out.extend((s, e, "email", self._rank["email"]) for s, e in self._email(text))
                continue
            for match in pattern.finditer(text):
                grouped = SPAN_GROUP in pattern.groupindex
                start, end = match.span(SPAN_GROUP) if grouped else match.span()
                piece = text[start:end]
                rank_name = class_id
                if class_id == "aadhaar":
                    digits = digits_only(piece)
                    if not verhoeff_valid(digits):
                        continue
                    solid = len(piece) == len(digits)
                    if solid and _SOLID_91_MOBILE.fullmatch(digits):
                        continue  # read as a mobile with its country code
                    rank_name = "aadhaar_solid" if solid else "aadhaar_grouped"
                elif self._validators[class_id] == "verhoeff" and not verhoeff_valid(
                    digits_only(piece)
                ):
                    continue
                out.append((start, end, class_id, self._rank[rank_name]))
        return out

    def scan(self, text: str) -> list[Span]:
        """The spans of one cell. A cell that would cost too much gives none: the step
        counts such cells with Polars and suggests redacting the column (see `too_costly`)."""
        if not text or self.too_costly(text):
            return []
        found = self._candidates(text)
        # The longer span wins. Equal length: the class priority, then the earlier one.
        found.sort(key=lambda item: (-(item[1] - item[0]), item[3], item[0]))
        kept: list[Span] = []
        for start, end, class_id, _ in found:
            if all(end <= span.start or start >= span.end for span in kept):
                kept.append(Span(start, end, class_id))
        kept.sort(key=lambda span: span.start)
        return kept
