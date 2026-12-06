"""Citations checked by Atlas, for models that have no citation feature of their own.

The model is asked to follow each statement with the words it relied on, copied from a
numbered passage: ``<cite source="2">deposits grew 4 percent</cite>``. Nothing the model
writes is trusted as a citation until the quote has been found in that passage. The
citation then carries the passage's own text and position, not the model's copy, so a
highlighted quote is always real text from the source.

``CitationParser`` turns the streamed text into the same events the Claude adapter yields:
text for a segment, and citations attached to it. A cited statement and its citations form
one segment; the text after them starts the next one.
"""

import re
from dataclasses import dataclass

import structlog

from app.modules.llm.answers import AnswerEvent, Citation, Passage, TextDelta

log = structlog.get_logger(__name__)

OPEN = "<cite"
CLOSE = "</cite>"
_TAG = re.compile(r'<cite\s+source\s*=\s*["\']?(\d+)["\']?\s*>(.*)', re.DOTALL)

# Quotes shorter than this match too easily to prove anything ("the", "2025").
MIN_QUOTE_CHARS = 8

# Curly quotes, en and em dashes and the no-break space, folded to their plain forms. Written
# as code points: the characters themselves look like the plain ones in an editor.
_FOLD = str.maketrans(
    {
        0x2018: "'",
        0x2019: "'",
        0x201C: '"',
        0x201D: '"',
        0x2013: "-",
        0x2014: "-",
        0x00A0: " ",
    }
)


def _normalize(text: str) -> tuple[str, list[int]]:
    """Fold case, quote marks, dashes and runs of whitespace.

    Returns the folded text and, for each of its characters, the index of the character in
    ``text`` it came from, so a match in the folded text maps back to the original.
    """
    chars: list[str] = []
    origin: list[int] = []
    for index, source in enumerate(text):
        # One character at a time: lowering can change the length ("İ" becomes "i" and a
        # combining dot), and each folded character must still point at its source.
        for char in source.translate(_FOLD).lower():
            if char.isspace():
                if chars and chars[-1] == " ":
                    continue
                char = " "
            chars.append(char)
            origin.append(index)
    return "".join(chars), origin


def escape_text(text: str) -> str:
    """Escape ``&`` and ``<`` so text can sit between the prompt's tags without forming one."""
    return text.replace("&", "&amp;").replace("<", "&lt;")


def unescape_text(text: str) -> str:
    """Undo ``escape_text`` (and ``&gt;``, which a model may write by analogy)."""
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


@dataclass(frozen=True, slots=True)
class Located:
    start: int
    end: int
    text: str


def locate_quote(quote: str, passage: str) -> Located | None:
    """Find ``quote`` in ``passage``. Returns the passage's own span, or None.

    Differences in case, spacing, quote marks and dashes are allowed. If the model shortened
    the quote with an ellipsis, the longest piece is looked up on its own.
    """
    pieces = [p.strip(" \t\n\"'") for p in re.split(r"\.\.\.|\u2026", quote)]
    candidate = max(pieces, key=len)
    folded_quote, _ = _normalize(candidate)
    folded_quote = folded_quote.strip()
    if len(folded_quote) < MIN_QUOTE_CHARS:
        return None

    folded_passage, origin = _normalize(passage)
    position = folded_passage.find(folded_quote)
    if position < 0:
        return None
    start = origin[position]
    end = origin[position + len(folded_quote) - 1] + 1
    return Located(start=start, end=end, text=passage[start:end])


class CitationParser:
    """Feed streamed model text in; get segment text and checked citations out."""

    def __init__(self, passages: list[Passage]) -> None:
        self._passages = passages
        self._buffer = ""
        self._segment = 0
        self._segment_has_text = False
        # After a citation, whitespace is held back: another citation may follow and belong
        # to the same statement. Anything else starts a new segment.
        self._after_citation = False
        self._held = ""
        self.checked = 0
        self.rejected = 0

    def feed(self, text: str) -> list[AnswerEvent]:
        self._buffer += text
        events: list[AnswerEvent] = []
        while self._buffer:
            start = self._buffer.find(OPEN)
            if start < 0:
                # Keep a tail that could be the beginning of a tag split across chunks.
                keep = _partial_tag_suffix(self._buffer)
                ready, self._buffer = (
                    self._buffer[: len(self._buffer) - keep],
                    self._buffer[len(self._buffer) - keep :],
                )
                events.extend(self._text(ready))
                break
            events.extend(self._text(self._buffer[:start]))
            end = self._buffer.find(CLOSE, start)
            if end < 0:
                self._buffer = self._buffer[start:]
                break
            events.extend(self._citation(self._buffer[start:end]))
            self._buffer = self._buffer[end + len(CLOSE) :]
        return events

    def finish(self) -> list[AnswerEvent]:
        """Flush what is left. An unclosed tag is dropped, but the text around it is kept."""
        rest, self._buffer = self._buffer, ""
        if rest.startswith(OPEN):
            log.warning("citations.unclosed_tag")
            rest = re.sub(r"^<cite[^>]*>", "", rest)
            self.rejected += 1
        events = self._text(rest)
        self._held = ""
        return events

    def _text(self, text: str) -> list[AnswerEvent]:
        text = text.replace(CLOSE, "")
        if not text:
            return []
        if self._after_citation:
            if not text.strip():
                self._held += text
                return []
            text, self._held = self._held + text, ""
            self._after_citation = False
            if self._segment_has_text:
                self._segment += 1
                self._segment_has_text = False
        self._segment_has_text = True
        return [TextDelta(self._segment, text)]

    def _citation(self, tag: str) -> list[AnswerEvent]:
        self._after_citation = True
        self._held = ""
        self.checked += 1
        match = _TAG.match(tag)
        if match is None:
            self.rejected += 1
            log.warning("citations.malformed_tag")
            return []
        index = int(match.group(1)) - 1  # the prompt numbers passages from 1
        if not 0 <= index < len(self._passages):
            self.rejected += 1
            log.warning("citations.unknown_passage", source=index + 1)
            return []
        # The model saw the passage escaped (see ``groq.build_user_message``), so it may copy
        # "AT&amp;T" for "AT&T". The quote as written is tried first, in case the passage
        # itself contains an entity.
        quote, passage = match.group(2), self._passages[index].text
        found = locate_quote(quote, passage)
        if found is None and unescape_text(quote) != quote:
            found = locate_quote(unescape_text(quote), passage)
        if found is None:
            self.rejected += 1
            log.warning("citations.quote_not_found", source=index + 1)
            return []
        return [
            Citation(
                segment=self._segment,
                passage_index=index,
                cited_text=found.text,
                start_char=found.start,
                end_char=found.end,
            )
        ]


def _partial_tag_suffix(text: str) -> int:
    """Length of the longest end of ``text`` that is a start of ``<cite``."""
    for length in range(min(len(OPEN) - 1, len(text)), 0, -1):
        if OPEN.startswith(text[-length:]):
            return length
    return 0
