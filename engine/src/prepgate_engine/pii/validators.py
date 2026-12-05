# SPDX-License-Identifier: Apache-2.0
"""Validators: the Verhoeff checksum, as a Polars expression and as a reference function.

The expression is what runs over columns. The reference function is plain Python for
single spans found by the text scanner, and for the test that holds the two together.
"""

import polars as pl

_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
AADHAAR_DIGITS = 12
_SEPARATORS = r"[ \-]"


def verhoeff_valid(digits: str) -> bool:
    """True when the digit string passes the Verhoeff checksum. Anything else is False."""
    if not digits or not digits.isascii() or not digits.isdigit():
        return False
    check = 0
    for place, char in enumerate(reversed(digits)):
        check = _D[check][_P[place % 8][ord(char) - 48]]
    return check == 0


def digits_only(text: str) -> str:
    return "".join(char for char in text if char.isascii() and char.isdigit())


def verhoeff_expr(value: pl.Expr, digits: int = AADHAAR_DIGITS) -> pl.Expr:
    """True where the cell, with spaces and hyphens removed, is `digits` digits that pass
    the checksum. False for every other cell. No cell is cast strictly, so nothing raises."""
    plain = value.str.replace_all(_SEPARATORS, "")
    exact = plain.str.contains(rf"^[0-9]{{{digits}}}$").fill_null(False)
    number = pl.when(exact).then(plain).cast(pl.Int64, strict=False).fill_null(0)
    table = pl.Series([cell for row in _D for cell in row], dtype=pl.Int64)
    check: pl.Expr | None = None
    for place in range(digits):
        digit = (number // (10**place)) % 10
        permuted = pl.lit(pl.Series(_P[place % 8], dtype=pl.Int64)).gather(digit)
        check = permuted if check is None else pl.lit(table).gather(check * 10 + permuted)
    assert check is not None
    return exact & (check == 0)
