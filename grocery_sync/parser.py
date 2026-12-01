"""Line parser for grocery items (SPEC.md §3.1, §3.2, §3.4).

`parse_line` is pure: no I/O, no DB, no Discord. It handles exactly one line.
"""

from __future__ import annotations

import re
from typing import TypedDict


class ParsedItem(TypedDict):
    name: str  # 1-100 chars, original case, single-spaced
    quantity: int  # 1-999, default 1
    size: str | None  # normalized "<number> <unit>", or None


MAX_NAME_LEN = 100
MIN_QUANTITY = 1
MAX_QUANTITY = 999

# §3.4 unit table: canonical unit -> accepted forms (matched case-insensitively).
UNIT_TABLE: dict[str, tuple[str, ...]] = {
    "g": ("g", "gram", "grams"),
    "kg": ("kg", "kilo", "kilos"),
    "mg": ("mg",),
    "oz": ("oz",),
    "fl oz": ("fl oz", "floz", "fl.oz"),
    "lb": ("lb", "lbs", "pound", "pounds"),
    "ml": ("ml",),
    "L": ("l", "liter", "liters", "litre", "litres"),
    "gal": ("gal", "gallon", "gallons"),
    "qt": ("qt", "quart", "quarts"),
    "pt": ("pt", "pint", "pints"),
    "ct": ("ct", "count"),
    "pk": ("pk", "pack", "packs"),
    "dozen": ("dozen", "doz"),
}

# Lower-cased accepted form -> canonical unit.
_UNIT_LOOKUP: dict[str, str] = {
    form.lower(): canonical
    for canonical, forms in UNIT_TABLE.items()
    for form in forms
}

# Integer, decimal (1.5) or simple fraction (1/2). ASCII digits only.
_NUMBER = r"[0-9]+(?:\.[0-9]+|/[0-9]+)?"
_NUMBER_RE = re.compile(rf"{_NUMBER}")

# One-token size such as "500g", "1.5kg", "16fl.oz". Single-word units only;
# longest forms first so "floz" isn't read as something shorter.
_SINGLE_WORD_FORMS = sorted(
    (f for f in _UNIT_LOOKUP if " " not in f), key=len, reverse=True
)
_SIZE_TOKEN_RE = re.compile(
    rf"({_NUMBER})({'|'.join(re.escape(f) for f in _SINGLE_WORD_FORMS)})",
    re.IGNORECASE,
)

_COUNT_RE = re.compile(r"[0-9]+")

# §3.2 step 1: one leading list marker.
_LIST_MARKER_RE = re.compile(r"^(?:[-*•]|\[ \]|\[[xX]\]|[0-9]+[.)])(?: |$)")


def _clean(text: str) -> str:
    collapsed = " ".join(text.split())
    return _LIST_MARKER_RE.sub("", collapsed, count=1).strip()


def _find_size(tokens: list[str]) -> tuple[int, int, str] | None:
    """Return (start, end, normalized size) for the first size, scanning left to right."""
    for i, tok in enumerate(tokens):
        m = _SIZE_TOKEN_RE.fullmatch(tok)
        if m:
            return i, i + 1, f"{m.group(1)} {_UNIT_LOOKUP[m.group(2).lower()]}"
        if not _NUMBER_RE.fullmatch(tok):
            continue
        # Prefer the three-token two-word unit ("16 fl oz") over two tokens.
        if i + 2 < len(tokens):
            unit = f"{tokens[i + 1]} {tokens[i + 2]}".lower()
            if unit in _UNIT_LOOKUP:
                return i, i + 3, f"{tok} {_UNIT_LOOKUP[unit]}"
        if i + 1 < len(tokens):
            unit = tokens[i + 1].lower()
            if unit in _UNIT_LOOKUP:
                return i, i + 2, f"{tok} {_UNIT_LOOKUP[unit]}"
    return None


def _take_quantity(tokens: list[str]) -> tuple[int, list[str]]:
    """Remove the first digits-only token valued 1-999; return (quantity, rest)."""
    for i, tok in enumerate(tokens):
        if _COUNT_RE.fullmatch(tok) and MIN_QUANTITY <= int(tok) <= MAX_QUANTITY:
            return int(tok), tokens[:i] + tokens[i + 1 :]
    return 1, tokens


def parse_line(text: str) -> ParsedItem | None:
    """Parse one line into an item, or None if there's no usable name."""
    cleaned = _clean(text)
    if not cleaned:
        return None
    tokens = cleaned.split(" ")

    size: str | None = None
    rest = tokens
    found = _find_size(tokens)
    if found:
        start, end, size = found
        rest = tokens[:start] + tokens[end:]

    quantity, name_tokens = _take_quantity(rest)

    if not name_tokens and size is not None:
        # §3.2 step 6: undo the size; the unit text becomes the name.
        size = None
        quantity, name_tokens = _take_quantity(tokens)

    if not name_tokens:
        return None

    name = " ".join(name_tokens)[:MAX_NAME_LEN].rstrip()
    return {"name": name, "quantity": quantity, "size": size}



def format_line(item: ParsedItem) -> str:
    """Build the text the bot posts for an item: ``"[quantity ][size ]name"`` (§3.1).

    The size goes before the name so a size-like phrase inside the name isn't
    matched first when the line is parsed again. The quantity is left out
    only when it's 1, the name has no digits-only token, and the line still
    parses back to the same item (a name like ``- eggs`` would lose its
    leading ``-`` as a list marker).

    §3.1 guarantees ``parse_line(format_line(x)) == x``. A few names can't
    meet that with the quantity in front: in ``2 pack of gum`` the quantity
    and the name's first word read back as the size ``2 pk``. For those, the
    quantity goes at the first position inside the name that parses back
    correctly (``pack 2 of gum``).
    """
    target = {"name": item["name"], "quantity": item["quantity"], "size": item["size"]}
    name_tokens = item["name"].split(" ")
    size_part = [] if item["size"] is None else [item["size"]]
    quantity = str(item["quantity"])

    if item["quantity"] == 1 and not any(_COUNT_RE.fullmatch(t) for t in name_tokens):
        text = " ".join(size_part + name_tokens)
        if parse_line(text) == target:
            return text
    template = " ".join([quantity] + size_part + name_tokens)
    if parse_line(template) == target:
        return template
    for i in range(len(name_tokens) + 1):
        text = " ".join(size_part + name_tokens[:i] + [quantity] + name_tokens[i:])
        if parse_line(text) == target:
            return text
    return template
