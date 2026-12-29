"""Turn Ajax's malfunction field into short readable text. Pure: no Home Assistant, no I/O, never raises.

Ajax (and foXaCe, which reduces it to a number) can report a device malfunction as a bare count, a list of codes, or
a list of objects. We have only seen empty lists in the wild so far, so this accepts every plausible shape and, when
it cannot recognise one, shows the plain values rather than hiding the fault.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ENTRIES = 10
MAX_TEXT_LENGTH = 80
_MAX_DEPTH = 2
_TEXT_KEYS = ("description", "message", "text", "title", "name", "type", "code")
_WHITESPACE = re.compile(r"[\s\x00-\x1f\x7f]+")


def _humanise(text: str) -> str:
    """'LOW_BATTERY' -> 'Low battery'; mixed-case sentences are kept as written."""
    cleaned = _WHITESPACE.sub(" ", text.replace("_", " ")).strip()
    if not cleaned:
        return ""
    if cleaned.isupper():
        cleaned = cleaned.lower()
    return (cleaned[0].upper() + cleaned[1:])[:MAX_TEXT_LENGTH].strip()


def _scalar(value: Any) -> str | None:
    """A string for a plain value; None for anything else (never calls an object's own __str__)."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _from_object(entry: dict[Any, Any]) -> str:
    for key in _TEXT_KEYS:
        value = entry.get(key)
        if isinstance(value, str) and (text := _humanise(value)):
            return text
    pairs = [f"{k}={s}" for k, v in entry.items() if isinstance(k, str) and (s := _scalar(v)) is not None]
    return _humanise_fallback(", ".join(pairs))


def _humanise_fallback(text: str) -> str:
    """Plain 'key=value' text: control characters removed and bounded, but not re-cased."""
    return _WHITESPACE.sub(" ", text).strip()[:MAX_TEXT_LENGTH]


def _collect(raw: Any, depth: int) -> list[str]:
    if isinstance(raw, str):
        return [t] if (t := _humanise(raw)) else []
    if isinstance(raw, dict):
        return [t] if (t := _from_object(raw)) else []
    if isinstance(raw, (list, tuple)) and depth < _MAX_DEPTH:
        found: list[str] = []
        for item in raw:
            found.extend(_collect(item, depth + 1))
        return found
    if (s := _scalar(raw)) is not None and depth > 0:
        return [t] if (t := _humanise(s)) else []
    return []


def describe_malfunctions(raw: Any) -> tuple[str, ...]:
    """Readable, de-duplicated, bounded reasons for a device malfunction; () when there is no detail.

    A bare number (how foXaCe stores it) says THAT something is wrong but not WHAT, so it gives ().
    """
    try:
        seen: dict[str, None] = {}
        for text in _collect(raw, 0):
            seen.setdefault(text, None)
            if len(seen) >= MAX_ENTRIES:
                break
        return tuple(seen)
    except Exception:  # noqa: BLE001 - this feeds a status display and must never break it
        return ()
