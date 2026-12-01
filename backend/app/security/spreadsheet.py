"""Spreadsheet (CSV/Excel) formula injection protection."""

from __future__ import annotations

from typing import Any

_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")


def safe_cell(value: Any) -> Any:
    """Return a value safe to write into a spreadsheet cell.

    Numbers are left untouched. Strings that a spreadsheet would interpret as a formula are
    prefixed with a single quote so they are rendered as literal text.
    """
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if text.startswith(_DANGEROUS_PREFIXES):
        # Allow plain negative numbers expressed as text.
        try:
            float(text)
            return text
        except ValueError:
            return "'" + text
    return text
