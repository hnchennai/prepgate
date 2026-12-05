# SPDX-License-Identifier: Apache-2.0
"""Format-valid synthetic identifiers. Built from random draws, never from a real record."""

from random import Random

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DIGITS = "0123456789"
PAN_HOLDER_LETTERS = "ABCFGHJLPT"
NOT_HOLDER_LETTERS = "DEIKMNOQRSUVWXYZ"

# ---------------------------------------------------------------- Verhoeff
# Built from the group law of the dihedral group D5 and the cycle form of the permutation,
# so this code and the typed tables in the test oracle are two separate statements.
_SIGMA = (1, 5, 7, 6, 2, 8, 3, 0, 9, 4)
_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def _mul(j: int, k: int) -> int:
    if j < 5:
        return (j + k) % 5 if k < 5 else 5 + (j + k - 5) % 5
    return 5 + (j - 5 - k) % 5 if k < 5 else (j - k) % 5


def _powers() -> tuple[tuple[int, ...], ...]:
    rows = [tuple(range(10))]
    for _ in range(7):
        rows.append(tuple(_SIGMA[x] for x in rows[-1]))
    return tuple(rows)


_D = tuple(tuple(_mul(j, k) for k in range(10)) for j in range(10))
_P = _powers()


def verhoeff_check_digit(body: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(body)):
        c = _D[c][_P[(i + 1) % 8][ord(ch) - 48]]
    return DIGITS[_INV[c]]


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][ord(ch) - 48]]
    return c == 0


# ---------------------------------------------------------------- new values
def digits(rng: Random, n: int) -> str:
    return f"{rng.randrange(10**n):0{n}d}"


def letters(rng: Random, n: int) -> str:
    return "".join(LETTERS[rng.randrange(26)] for _ in range(n))


def new_pan(rng: Random, holder: str = "P") -> str:
    return letters(rng, 3) + holder + letters(rng, 1) + digits(rng, 4) + letters(rng, 1)


def new_aadhaar(rng: Random) -> str:
    body = DIGITS[2 + rng.randrange(8)] + digits(rng, 10)
    return body + verhoeff_check_digit(body)


def new_mobile(rng: Random) -> str:
    return DIGITS[6 + rng.randrange(4)] + digits(rng, 9)


def new_ifsc(rng: Random, bank_code: str) -> str:
    """Bank code, a zero, then six characters. One of the six is always a letter.

    Most real branch codes are six digits. The letter keeps a generated code from
    matching one of them by chance.
    """
    tail = list(digits(rng, 6))
    tail[rng.randrange(6)] = LETTERS[rng.randrange(26)]
    return bank_code + "0" + "".join(tail)


# Excel keeps 15 significant digits. A number one digit longer loses its last digit to 0.
EXCEL_DIGITS = 15
TRUNCATED_LENGTH = EXCEL_DIGITS + 1


def new_account(rng: Random, length: int, leading_zeros: int = 0) -> str:
    """All digits. A 16-digit account ends in 0 one time in ten, as real ones do. Any
    other length never ends in 0, so a longer zero tail is always a planted truncation.

    The 16-digit zero comes from the digits already drawn (their sum ends in 0), not from
    another draw.
    """
    head = "0" * leading_zeros
    first = "" if leading_zeros else DIGITS[1 + rng.randrange(9)]
    middle = digits(rng, length - len(head) - len(first) - 1)
    last = DIGITS[1 + rng.randrange(9)]
    if length == TRUNCATED_LENGTH and sum(int(digit) for digit in middle) % 10 == 0:
        last = "0"
    return head + first + middle + last


def new_email(rng: Random, first: str, last: str, domains: tuple[str, ...]) -> str:
    """ASCII local part made from name words and a number. Reserved domains only."""
    a = "".join(ch for ch in first.lower() if "a" <= ch <= "z") or "user"
    b = "".join(ch for ch in last.lower() if "a" <= ch <= "z") or "acct"
    style = rng.randrange(4)
    number = rng.randrange(1, 9999)
    if style == 0:
        local = f"{a}.{b}{number}"
    elif style == 1:
        local = f"{a}{number}"
    elif style == 2:
        local = f"{a[0]}{b}_{number}"
    else:
        local = f"{b}.{a}{number % 100}"
    return f"{local}@{domains[rng.randrange(len(domains))]}"


# ---------------------------------------------------------------- format variants
PAN_VARIANTS = ("upper", "lower", "lower_trailing_space", "upper_leading_space")
AADHAAR_VARIANTS = ("solid", "spaced_4_4_4", "hyphen_4_4_4")
MOBILE_VARIANTS = (
    "plain",
    "plus91",
    "plus91_space",
    "plus91_hyphen",
    "paren_plus91",
    "prefix_91",
    "prefix_0",
    "split_5_5",
    "split_3_3_4",
    "split_4_3_3",
)
EMAIL_VARIANTS = ("lower", "upper", "mixed_case")
IFSC_VARIANTS = ("upper", "lower")


def fmt_pan(pan: str, variant: str) -> str:
    if variant == "upper":
        return pan
    if variant == "lower":
        return pan.lower()
    if variant == "lower_trailing_space":
        return pan.lower() + " "
    if variant == "upper_leading_space":
        return " " + pan
    raise ValueError(variant)


def fmt_aadhaar(a: str, variant: str) -> str:
    if variant == "solid":
        return a
    sep = " " if variant == "spaced_4_4_4" else "-"
    return f"{a[:4]}{sep}{a[4:8]}{sep}{a[8:]}"


def fmt_mobile(m: str, variant: str) -> str:
    if variant == "plain":
        return m
    if variant == "plus91":
        return "+91" + m
    if variant == "plus91_space":
        return "+91 " + m
    if variant == "plus91_hyphen":
        return "+91-" + m
    if variant == "paren_plus91":
        return "(+91) " + m
    if variant == "prefix_91":
        return "91" + m
    if variant == "prefix_0":
        return "0" + m
    if variant == "split_5_5":
        return f"{m[:5]} {m[5:]}"
    if variant == "split_3_3_4":
        return f"{m[:3]}-{m[3:6]}-{m[6:]}"
    if variant == "split_4_3_3":
        return f"{m[:4]}.{m[4:7]}.{m[7:]}"
    raise ValueError(variant)


def fmt_email(e: str, variant: str) -> str:
    if variant == "lower":
        return e
    if variant == "upper":
        return e.upper()
    local, domain = e.split("@")
    return local.capitalize() + "@" + domain.capitalize()


def fmt_ifsc(code: str, variant: str) -> str:
    return code if variant == "upper" else code.lower()


def sci_text(number: str) -> str:
    """The text Excel's General format shows for a long whole number: six significant digits."""
    n = int(number)
    exponent = len(str(n)) - 1
    if exponent > 5:
        scale = 10 ** (exponent - 5)
        mantissa = (n + scale // 2) // scale
    else:
        mantissa = n * 10 ** (5 - exponent)
    if mantissa >= 1_000_000:
        mantissa //= 10
        exponent += 1
    text = str(mantissa)
    fraction = text[1:].rstrip("0")
    head = text[0] + ("." + fraction if fraction else "")
    return f"{head}E+{exponent:02d}"
