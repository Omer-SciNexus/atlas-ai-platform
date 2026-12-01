"""Personal data detection: checked patterns, overlaps, redaction and summaries."""

import itertools

import pytest

from app.modules.guardrails.pii import BLOCKING, LABELS, find, redact, summary


def kinds(text: str) -> list[str]:
    return [f.kind for f in find(text)]


@pytest.mark.parametrize(
    "card", ["4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111", "5500005555555559"]
)
def test_luhn_valid_cards_are_found(card: str) -> None:
    findings = find(f"Card: {card}.")
    assert [f.kind for f in findings] == ["credit_card"]
    assert f"Card: {card}."[findings[0].start : findings[0].end] == card


def test_luhn_invalid_card_is_not_a_card() -> None:
    assert "credit_card" not in kinds("Card: 4111 1111 1111 1112.")


def test_valid_iban_is_found_and_invalid_is_not() -> None:
    assert kinds("Pay GB82 WEST 1234 5698 7654 32 today") == ["iban"]
    assert kinds("Pay GB82WEST12345698765432 today") == ["iban"]
    assert "iban" not in kinds("Pay GB82 WEST 1234 5698 7654 33 today")


@pytest.mark.parametrize(
    ("ssn", "found"),
    [
        ("123-45-6789", True),
        ("000-12-3456", False),
        ("666-12-3456", False),
        ("900-12-3456", False),
        ("123-00-6789", False),
        ("123-45-0000", False),
    ],
)
def test_ssn_exclusions(ssn: str, found: bool) -> None:
    assert ("us_ssn" in kinds(f"SSN {ssn}")) is found


@pytest.mark.parametrize("phone", ["+1 415 555 0134", "(415) 555-0134", "415-555-0134"])
def test_phone_numbers(phone: str) -> None:
    assert kinds(f"Call {phone} now") == ["phone"]


def test_short_numbers_are_not_phones() -> None:
    assert find("Call ext 555-0134") == []


def test_email() -> None:
    assert kinds("Write to jane.doe+x@bank.example.com please") == ["email"]


def test_ordinary_numbers_are_not_personal_data() -> None:
    assert find("Revenue was 1,234,567 in 2025; ref 2025-11-30; 12 accounts.") == []


def test_card_followed_by_cvv_is_still_a_card() -> None:
    # A CVV or expiry written right after the number must not hide the card.
    assert kinds("Card 4111 1111 1111 1111 123") == ["credit_card"]
    assert kinds("Card 4111-1111-1111-1111, CVV 123") == ["credit_card"]
    assert kinds("Amex 3782 822463 10005 exp 12/29") == ["credit_card"]


def test_card_like_number_that_fails_luhn_is_not_a_phone() -> None:
    assert kinds("order 1234 5678 9012 3456") == []


def test_findings_do_not_overlap_and_are_sorted() -> None:
    text = "a@b.io 4111 1111 1111 1111 and 123-45-6789"
    findings = find(text)
    assert [f.kind for f in findings] == ["email", "credit_card", "us_ssn"]
    spans = [(f.start, f.end) for f in findings]
    assert spans == sorted(spans)
    assert all(a[1] <= b[0] for a, b in itertools.pairwise(spans))


def test_redact_replaces_each_finding_with_its_kind() -> None:
    assert redact("mail a.b@x.io card 4111111111111111 end") == (
        "mail [EMAIL] card [CREDIT_CARD] end"
    )
    assert redact("nothing here") == "nothing here"


def test_summary_counts_by_kind() -> None:
    findings = find("a@b.io c@d.io 123-45-6789")
    assert summary(findings) == {"email": 2, "us_ssn": 1}
    assert summary([]) == {}


def test_blocking_kinds_and_labels() -> None:
    assert frozenset({"credit_card", "us_ssn", "iban"}) == BLOCKING
    assert set(LABELS) == {"email", "phone", "credit_card", "us_ssn", "iban"}
