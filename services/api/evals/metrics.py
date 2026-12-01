"""Scoring functions. Pure, so they are tested on their own (tests/unit/test_eval_metrics.py)."""

import math
import re
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any


def first_rank(ranked: Sequence[str], relevant: str) -> int | None:
    """1-based position of ``relevant`` in ``ranked``, or None."""
    for position, item in enumerate(ranked, start=1):
        if item == relevant:
            return position
    return None


def hit_at(ranked: Sequence[str], relevant: str, k: int) -> float:
    rank = first_rank(ranked, relevant)
    return 1.0 if rank is not None and rank <= k else 0.0


def reciprocal_rank(ranked: Sequence[str], relevant: str) -> float:
    rank = first_rank(ranked, relevant)
    return 0.0 if rank is None else 1.0 / rank


def ndcg_at(ranked: Sequence[str], relevant: str, k: int) -> float:
    """Binary relevance, one relevant item: the ideal ranking puts it first (IDCG = 1)."""
    rank = first_rank(ranked[:k], relevant)
    return 0.0 if rank is None else 1.0 / math.log2(rank + 1)


def dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Lower case, no thousands separators, dollar signs or non-breaking hyphens."""
    text = text.lower().replace(",", "").replace("$", "").replace(chr(0x2011), "-")
    return _SPACES.sub(" ", text).strip()


def contains_all(text: str, expected: Sequence[str]) -> bool:
    haystack = normalize(text)
    return all(normalize(e) in haystack for e in expected)


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def percentile(values: Sequence[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[index]


def _cell(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]  # an ISO timestamp from the API: compare the day
    return value


def same_result(gold: Sequence[Sequence[Any]], got: Sequence[Sequence[Any]]) -> bool:
    """Execution accuracy, leniently: the result has the same rows as the gold query once
    each gold column is matched to its own result column. Extra columns, column order,
    column names and row order do not matter; which values sit together in a row does.

    Columns are matched by trying every assignment of gold columns to distinct result
    columns whose values (as a multiset) are the same, then comparing whole rows. Results
    here have a few columns, so the search is small."""
    if len(gold) != len(got):
        return False
    if not gold:
        return True
    gold_rows = [[_cell(v) for v in row] for row in gold]
    got_rows = [[_cell(v) for v in row] for row in got]
    width = len(got_rows[0])
    got_columns = [Counter(row[j] for row in got_rows) for j in range(width)]
    candidates = [
        [j for j in range(width) if got_columns[j] == Counter(row[i] for row in gold_rows)]
        for i in range(len(gold_rows[0]))
    ]
    wanted = Counter(tuple(row) for row in gold_rows)

    def assign(i: int, chosen: list[int]) -> bool:
        if i == len(candidates):
            return Counter(tuple(row[j] for j in chosen) for row in got_rows) == wanted
        return any(assign(i + 1, [*chosen, j]) for j in candidates[i] if j not in chosen)

    return assign(0, [])
