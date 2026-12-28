"""Small text helpers for terminal output."""

from __future__ import annotations


def table(rows, headers) -> list:
    """Render an aligned plain-text table; None cells become a dash."""
    rows = [[_cell(value) for value in row] for row in rows]
    headers = [str(header) for header in headers]
    widths = [len(header) for header in headers]
    for row in rows:
        for index, value in enumerate(row[: len(headers)]):
            widths[index] = max(widths[index], len(" ".join(value.split())))
    lines = [_pad_row(headers, widths), " ".join("-" * width for width in widths)]
    lines.extend(_pad_row(row, widths) for row in rows)
    return lines


def _cell(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _pad_row(cells, widths) -> str:
    parts = []
    for index, width in enumerate(widths):
        cell = cells[index] if index < len(cells) else ""
        cell = " ".join(cell.split())
        parts.append(cell.ljust(width))
    return " ".join(parts).rstrip()


def human_bytes(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return "%.0f%s" % (size, unit) if unit == "B" else "%.1f%s" % (size, unit)
        size /= 1024.0
    return "%.1fGB" % size  # pragma: no cover


def plural(count: int, singular: str, plural_form: str = None) -> str:
    return "%d %s" % (count, singular if count == 1 else (plural_form or singular + "s"))


def bullets(items, indent: str = "  ") -> list:
    return ["%s- %s" % (indent, item) for item in items]


def short_sha(value: str, width: int = 12) -> str:
    return (value or "")[:width]


def format_ms(value: float) -> str:
    return "%.3fms" % float(value or 0.0)
