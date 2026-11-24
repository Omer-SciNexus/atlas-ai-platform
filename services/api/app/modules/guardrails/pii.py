"""Personal data detection, for data-loss prevention and for logs.

Used in two places:

- **Outbound actions.** Before an agent's message or CRM note can leave Atlas, its text is
  scanned. Card numbers, social security numbers and bank account numbers block the action;
  e-mail addresses and phone numbers are shown to the approver as a warning
  (docs/adr/0016).
- **Logs.** A structlog processor masks personal data in log events, so a stray value
  never lands in a log store (``app.core.logging``).

Patterns are checked further where possible (Luhn for cards, mod-97 for IBANs), which keeps
false alarms on ordinary numbers low.
"""

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["email", "phone", "credit_card", "us_ssn", "iban"]

# Kinds that must never leave Atlas through an agent action.
BLOCKING: frozenset[Kind] = frozenset({"credit_card", "us_ssn", "iban"})

LABELS: dict[Kind, str] = {
    "email": "e-mail address",
    "phone": "phone number",
    "credit_card": "card number",
    "us_ssn": "social security number",
    "iban": "bank account number (IBAN)",
}

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# The layouts cards are written in: 4-4-4-4 (and 4-4-4-1..7 for 13 to 19 digits), Amex
# 4-6-5, or one unbroken run. Matching a layout, not "any 13 to 19 digits", keeps a CVV or
# an expiry date written right after the number from spoiling the match.
_CARD = re.compile(
    r"(?<![\d-])(?:"
    r"\d{4}([ -]?)\d{4}\1\d{4}\1\d{1,7}"
    r"|\d{4}([ -]?)\d{6}\2\d{4,5}"
    r"|\d{13,19}"
    r")(?![\d-])"
)
_SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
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
    compact = value.replace(" ", "")
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    number = "".join(str(int(c, 36)) for c in rearranged)
    return int(number) % 97 == 1


def find(text: str) -> list[PiiFinding]:
    findings: list[PiiFinding] = []
    taken: list[tuple[int, int]] = []

    def add(kind: Kind, match: re.Match[str]) -> None:
        start, end = match.span()
        if any(start < e and s < end for s, e in taken):
            return
        taken.append((start, end))
        findings.append(PiiFinding(kind, start, end))

    for m in _EMAIL.finditer(text):
        add("email", m)
    for m in _IBAN.finditer(text):
        if _iban_valid(m.group()):
            add("iban", m)
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            add("credit_card", m)
    for m in _SSN.finditer(text):
        add("us_ssn", m)
    for m in _PHONE.finditer(text):
        if sum(c.isdigit() for c in m.group()) >= 9:
            add("phone", m)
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
