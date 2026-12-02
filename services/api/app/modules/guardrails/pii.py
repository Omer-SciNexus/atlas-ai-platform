"""Personal data detection, for data-loss prevention and for logs.

Used in two places:

- **Outbound actions.** Before an agent's message or CRM note can leave Atlas, every text
  argument of the action is scanned. Card numbers, social security numbers and bank details
  (IBANs, US routing numbers) block the action; e-mail addresses and phone numbers are shown
  to the approver as a warning (docs/adr/0016).
- **Logs.** A structlog processor masks personal data in log events, so a stray value
  never lands in a log store (``app.core.logging``).

Patterns are checked further where possible (Luhn for cards, mod-97 for IBANs, the ABA
checksum for routing numbers), which keeps false alarms on ordinary numbers low.

Card numbers are matched after their separators are normalised: digits may be grouped with
spaces, dots or dashes (mixed, or one between every digit), so ``4111.1111.1111.1111`` and
``4 1 1 1 1 1 1 1 ...`` are found as well as the usual layouts.
"""

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["email", "phone", "credit_card", "us_ssn", "iban", "us_routing"]

# Kinds that must never leave Atlas through an agent action.
BLOCKING: frozenset[Kind] = frozenset({"credit_card", "us_ssn", "iban", "us_routing"})

LABELS: dict[Kind, str] = {
    "email": "e-mail address",
    "phone": "phone number",
    "credit_card": "card number",
    "us_ssn": "social security number",
    "iban": "bank account number (IBAN)",
    "us_routing": "bank routing number (ABA)",
}

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# A run of digit groups. Between two groups: up to three spaces, or one dot or dash with up to
# two spaces on each side. Which runs are card numbers is decided in ``_cards``.
_DIGIT_RUN = re.compile(r"(?<!\d)\d+(?:(?:[ \t]{0,2}[.\-][ \t]{0,2}|[ \t]{1,3})\d+)*(?!\d)")
_DIGITS = re.compile(r"\d+")
_SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b", re.IGNORECASE)
# Nine digits on their own (not part of a longer number, a date or an id).
_ROUTING = re.compile(r"(?<![\w.-])\d{9}(?![\w-]|\.\d)")
_PHONE = re.compile(
    r"(?<![\w.])(?<!\d[ -])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])"
    r"\d{3,4}[ .-]\d{3,4}(?![\w.]|[ -]\d)"
)


@dataclass(frozen=True, slots=True)
class PiiFinding:
    kind: Kind
    start: int
    end: int


def _luhn(digits: str) -> bool:
    total = 0
    for i, char in enumerate(reversed(digits)):
        d = int(char)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _iban_valid(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    number = "".join(str(int(c, 36)) for c in rearranged)
    return int(number) % 97 == 1


# The first two digits of a US routing number: Federal Reserve districts (00-12), thrift
# institutions (21-32), electronic transactions (61-72) and traveler's checks (80).
_ROUTING_PREFIXES = frozenset(
    [f"{n:02d}" for n in (*range(13), *range(21, 33), *range(61, 73))] + ["80"]
)


def _routing_valid(digits: str) -> bool:
    if digits[:2] not in _ROUTING_PREFIXES:
        return False
    d = [int(c) for c in digits]
    return (3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + d[2] + d[5] + d[8]) % 10 == 0


def _card_layout(sizes: tuple[int, ...]) -> bool:
    """Whether digit groups of these sizes are written the way card numbers are.

    One unbroken run; 4-4-4-x (13 to 19 digits); Amex 4-6-5 (and 4-6-4); or one digit per
    group (that whole run of single digits, see _cards). Requiring a layout, rather than
    any 13 to 19 digits, keeps a CVV or an expiry date written right after the number from
    spoiling the match, and keeps a list of ordinary numbers from looking like a card.
    """
    total = sum(sizes)
    if not 13 <= total <= 19:
        return False
    if len(sizes) == 1:
        return True
    if 4 <= len(sizes) <= 5 and all(s == 4 for s in sizes[:-1]):
        return True
    if sizes in ((4, 6, 4), (4, 6, 5)):
        return True
    return all(s == 1 for s in sizes)


def _whole_single_digit_run(groups: list[tuple[int, int]], i: int, j: int) -> bool:
    def single(k: int) -> bool:
        return 0 <= k < len(groups) and groups[k][1] - groups[k][0] == 1

    return not single(i - 1) and not single(j + 1)


def _cards(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for run in _DIGIT_RUN.finditer(text):
        groups = [m.span() for m in _DIGITS.finditer(text, run.start(), run.end())]
        i = 0
        while i < len(groups):
            # The longest card-shaped window that starts at this group and passes Luhn.
            match = None
            for j in range(min(len(groups), i + 19) - 1, i - 1, -1):
                window = groups[i : j + 1]
                sizes = tuple(e - s for s, e in window)
                if set(sizes) == {1} and not _whole_single_digit_run(groups, i, j):
                    # Spaced-out digits count only as a whole: any 13 of 16 spaced digits
                    # would pass Luhn one time in ten.
                    continue
                if _card_layout(sizes):
                    digits = "".join(text[s:e] for s, e in window)
                    if _luhn(digits):
                        match = j
                        break
            if match is None:
                i += 1
                continue
            spans.append((groups[i][0], groups[match][1]))
            i = match + 1
    return spans


def find(text: str) -> list[PiiFinding]:
    findings: list[PiiFinding] = []
    taken: list[tuple[int, int]] = []

    def add(kind: Kind, start: int, end: int) -> None:
        if any(start < e and s < end for s, e in taken):
            return
        taken.append((start, end))
        findings.append(PiiFinding(kind, start, end))

    for m in _EMAIL.finditer(text):
        add("email", *m.span())
    for m in _IBAN.finditer(text):
        if _iban_valid(m.group()):
            add("iban", *m.span())
    for start, end in _cards(text):
        add("credit_card", start, end)
    for m in _SSN.finditer(text):
        add("us_ssn", *m.span())
    for m in _ROUTING.finditer(text):
        if _routing_valid(m.group()):
            add("us_routing", *m.span())
    for m in _PHONE.finditer(text):
        if sum(c.isdigit() for c in m.group()) >= 9:
            add("phone", *m.span())
    return sorted(findings, key=lambda f: f.start)


def redact(text: str) -> str:
    """Replace each finding with its kind, for example ``[EMAIL]``."""
    out: list[str] = []
    position = 0
    for f in find(text):
        out.append(text[position : f.start])
        out.append(f"[{f.kind.upper()}]")
        position = f.end
    out.append(text[position:])
    return "".join(out)


def summary(findings: list[PiiFinding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    return counts
