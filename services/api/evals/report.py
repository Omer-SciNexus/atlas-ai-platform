"""Markdown and JSON reports for a suite run."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.suites import SuiteResult

REPORTS = Path(__file__).resolve().parent / "reports"


def _value(value: float) -> str:
    return f"{value:.0f}" if float(value).is_integer() and value > 1 else f"{value:.3g}"


def markdown(result: SuiteResult, *, title: str | None = None) -> str:
    lines = [f"# {title or result.name.capitalize() + ' evaluation'}", ""]
    lines.append(f"Run at {datetime.now(UTC):%Y-%m-%d %H:%M} UTC.")
    lines.append("")
    lines.extend(f"- {note}" for note in result.notes)
    lines.append("")
    metrics = list(dict.fromkeys(m for group in result.summary.values() for m in group))
    if result.name == "retrieval":
        lines.append("| Variant | " + " | ".join(metrics) + " |")
        lines.append("|---|" + "---|" * len(metrics))
        for variant, values in result.summary.items():
            cells = [_value(values[m]) if m in values else "" for m in metrics]
            lines.append(f"| {variant} | " + " | ".join(cells) + " |")
    else:
        for group, values in result.summary.items():
            lines.append(f"**{group}**")
            lines.append("")
            lines.append("| Metric | Value |")
            lines.append("|---|---|")
            lines.extend(f"| {m} | {_value(v)} |" for m, v in values.items())
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write(result: SuiteResult, directory: Path = REPORTS) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{result.name}.md"
    path.write_text(markdown(result), encoding="utf-8", newline="\n")
    data: dict[str, Any] = {
        "suite": result.name,
        "run_at": datetime.now(UTC).isoformat(),
        "summary": result.summary,
        "notes": result.notes,
        "rows": result.rows,
    }
    (directory / f"{result.name}.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path
