"""Quotes written by the model are checked against the passage before they count."""

import pytest

from app.modules.llm.answers import AnswerEvent, Citation, Passage, TextDelta
from app.modules.llm.citations import CitationParser, locate_quote

PASSAGE = (
    "Net interest income rose 12 percent to $4.2 billion in 2025.\n\n"
    "Deposits grew \u201cmodestly\u201d \u2014 about 3 percent."
)
PASSAGES = [Passage("10-K", PASSAGE), Passage("Q3", "Headcount was flat at 9,800 employees.")]


def test_an_exact_quote_is_found_with_its_position() -> None:
    found = locate_quote("rose 12 percent to $4.2 billion", PASSAGE)
    assert found is not None
    assert PASSAGE[found.start : found.end] == found.text == "rose 12 percent to $4.2 billion"


@pytest.mark.parametrize(
    "quote",
    [
        "NET INTEREST INCOME rose 12 percent",  # case
        "Net  interest\nincome rose",  # spacing
        'Deposits grew "modestly" - about 3 percent',  # straight quotes and a hyphen
        '"rose 12 percent to $4.2 billion"',  # wrapped in quote marks
    ],
)
def test_small_differences_in_the_copy_are_allowed(quote: str) -> None:
    found = locate_quote(quote, PASSAGE)
    assert found is not None
    # The citation carries the passage's own text, not the model's copy.
    assert found.text == PASSAGE[found.start : found.end]


def test_positions_stay_exact_when_lowering_changes_the_length() -> None:
    # "İ" (capital I with a dot) lowers to two characters: "i" and a combining dot.
    passage = "İstanbul branch: deposits grew 7 percent in İzmir and Ankara."
    found = locate_quote("deposits grew 7 percent", passage)
    assert found is not None
    assert (found.start, found.end) == (17, 40)
    assert found.text == passage[found.start : found.end] == "deposits grew 7 percent"

    found = locate_quote("İSTANBUL BRANCH: deposits", passage)
    assert found is not None
    assert found.text == "İstanbul branch: deposits"

    found = locate_quote("7 percent in İzmir and Ankara", passage)
    assert found is not None
    assert found.text == "7 percent in İzmir and Ankara"


def test_an_ellipsis_falls_back_to_the_longest_piece() -> None:
    found = locate_quote("Net interest income rose 12 percent ... in 2025", PASSAGE)
    assert found is not None
    assert found.text == "Net interest income rose 12 percent"


@pytest.mark.parametrize(
    "quote",
    [
        "Net interest income fell 12 percent",  # changed wording
        "Revenue was $9 billion",  # not in the passage
        "2025",  # too short to prove anything
        "",
    ],
)
def test_a_quote_that_is_not_in_the_passage_is_rejected(quote: str) -> None:
    assert locate_quote(quote, PASSAGE) is None


def _run(chunks: list[str]) -> tuple[list[AnswerEvent], CitationParser]:
    parser = CitationParser(PASSAGES)
    events: list[AnswerEvent] = []
    for chunk in chunks:
        events.extend(parser.feed(chunk))
    events.extend(parser.finish())
    return events, parser


def _text_by_segment(events: list[AnswerEvent]) -> dict[int, str]:
    segments: dict[int, str] = {}
    for event in events:
        if isinstance(event, TextDelta):
            segments[event.segment] = segments.get(event.segment, "") + event.text
    return segments


def _citations(events: list[AnswerEvent]) -> list[Citation]:
    return [e for e in events if isinstance(e, Citation)]


ANSWER = (
    "Net interest income rose 12 percent."
    '<cite source="1">Net interest income rose 12 percent to $4.2 billion</cite>'
    " Headcount did not change."
    '<cite source="2">Headcount was flat at 9,800 employees</cite>'
)


def test_each_cited_statement_is_its_own_segment() -> None:
    events, parser = _run([ANSWER])
    assert _text_by_segment(events) == {
        0: "Net interest income rose 12 percent.",
        1: " Headcount did not change.",
    }
    citations = _citations(events)
    assert [(c.segment, c.passage_index) for c in citations] == [(0, 0), (1, 1)]
    assert citations[0].cited_text == "Net interest income rose 12 percent to $4.2 billion"
    assert (parser.checked, parser.rejected) == (2, 0)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11])
def test_tags_split_across_chunks_give_the_same_result(size: int) -> None:
    whole, _ = _run([ANSWER])
    chunks = [ANSWER[i : i + size] for i in range(0, len(ANSWER), size)]
    split, _ = _run(chunks)
    assert _text_by_segment(split) == _text_by_segment(whole)
    assert _citations(split) == _citations(whole)


def test_markup_never_reaches_the_answer_text() -> None:
    events, _ = _run([ANSWER])
    text = "".join(_text_by_segment(events).values())
    assert "<" not in text
    assert "cite" not in text


def test_two_citations_for_one_statement_stay_on_it() -> None:
    events, _ = _run(
        [
            "Income rose while headcount held."
            '<cite source="1">Net interest income rose 12 percent</cite> '
            '<cite source="2">Headcount was flat at 9,800</cite>'
            " Nothing else changed."
        ]
    )
    assert [c.segment for c in _citations(events)] == [0, 0]
    assert _text_by_segment(events)[1] == " Nothing else changed."


@pytest.mark.parametrize(
    "tag",
    [
        '<cite source="1">Net interest income fell sharply this year</cite>',  # invented quote
        '<cite source="7">Net interest income rose 12 percent</cite>',  # no passage 7
        '<cite source="0">Net interest income rose 12 percent</cite>',  # numbered from 1
        "<cite>Net interest income rose 12 percent</cite>",  # no source
    ],
)
def test_unverifiable_citations_are_dropped_but_the_text_is_kept(tag: str) -> None:
    events, parser = _run(["Income rose.", tag, " More text."])
    assert _citations(events) == []
    assert "".join(_text_by_segment(events).values()) == "Income rose. More text."
    assert parser.rejected == 1


def test_an_unclosed_tag_at_the_end_is_dropped() -> None:
    events, parser = _run(['Income rose.<cite source="1">Net interest inc'])
    assert _citations(events) == []
    assert _text_by_segment(events) == {0: "Income rose.Net interest inc"}
    assert parser.rejected == 1


def test_text_that_only_looks_like_a_tag_is_kept() -> None:
    events, _ = _run(["Margins were <ci", "rca 3 percent."])
    assert _text_by_segment(events) == {0: "Margins were <circa 3 percent."}
