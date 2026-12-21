"""Split a reply into radio-sized parts.

A MeshCore text payload is at most 155 bytes of UTF-8 if repeaters are to pass
it on (see ``MAX_PAYLOAD_BYTES``). On a channel the radio prepends
``"<node name>: "`` inside that budget, so the usable room per part is
``155 - len(name.encode()) - 2``. Splits happen at spaces where possible and
never inside a UTF-8 sequence or an emoji / combining cluster.
"""

from __future__ import annotations

import re
import unicodedata

# The radio takes up to 160 bytes, but with its 5-byte timestamp/flags header
# anything over 155 encrypts to an 11th cipher block, and repeaters on the
# mesh did not pass those on (0 of about 20 sends of 156-159 bytes were
# repeated, while 155 and under were). 155 keeps every part repeatable.
MAX_PAYLOAD_BYTES = 155
MAX_PARTS = 3
ELLIPSIS = "..."
# MeshCore node names are at most 31 bytes; assume the worst when unknown.
UNKNOWN_NAME_BYTES = 31
MIN_BUDGET = 24

_WS = re.compile(r"\s+")


def blen(text: str) -> int:
    return len(text.encode("utf-8"))


def prefix_bytes(node_name: str | None, *, is_channel: bool) -> int:
    """Bytes the radio adds in front of our text (channel messages only)."""
    if not is_channel:
        return 0
    if node_name is None:
        return UNKNOWN_NAME_BYTES + 2
    return blen(node_name) + 2


def _is_extender(ch: str) -> bool:
    """Characters that must stay attached to the character before them."""
    cp = ord(ch)
    if cp == 0x200D:  # zero-width joiner
        return True
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:  # variation selectors
        return True
    if 0x1F3FB <= cp <= 0x1F3FF:  # skin tone modifiers
        return True
    if 0xE0020 <= cp <= 0xE007F:  # emoji tag sequence
        return True
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def _is_regional(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _safe_cut(text: str, max_bytes: int) -> int:
    """Return a char index <= the byte budget that does not split a cluster."""
    used = 0
    i = 0
    while i < len(text):
        size = blen(text[i])
        if used + size > max_bytes:
            break
        used += size
        i += 1
    if i >= len(text):
        return i
    return _back_off(text, i)


def _back_off(text: str, cut: int) -> int:
    """Move a cut at char index ``cut`` back so it splits no emoji / cluster."""
    if cut >= len(text):
        return len(text)
    i = cut
    # Back off while the next char glues onto the previous one, or the previous
    # one is a joiner waiting for its partner.
    while cut > 0 and (_is_extender(text[cut]) or text[cut - 1] == "‍"):
        cut -= 1
    # Keep regional-indicator flag pairs together.
    if cut > 0 and _is_regional(text[cut]) and _is_regional(text[cut - 1]):
        run = 0
        j = cut - 1
        while j >= 0 and _is_regional(text[j]):
            run += 1
            j -= 1
        if run % 2 == 1:
            cut -= 1
    if cut == 0:
        # One cluster is bigger than the whole budget: fall back to a plain
        # code point boundary so we always make progress.
        cut = max(i, 1)
    return cut


def _hard_split(word: str, budget: int) -> list[str]:
    pieces: list[str] = []
    while blen(word) > budget:
        cut = _safe_cut(word, budget)
        pieces.append(word[:cut])
        word = word[cut:]
    if word:
        pieces.append(word)
    return pieces


def _truncate_with_ellipsis(text: str, budget: int) -> str:
    room = budget - blen(ELLIPSIS)
    if blen(text) <= room:
        return text + ELLIPSIS
    cut = _safe_cut(text, room)
    head = text[:cut]
    space = head.rfind(" ")
    if space >= len(head) // 2:
        head = head[:space]
    return head.rstrip() + ELLIPSIS


def split_reply(
    text: str,
    *,
    max_bytes: int = MAX_PAYLOAD_BYTES,
    prefix: int = 0,
    max_parts: int = MAX_PARTS,
) -> list[str]:
    """Split ``text`` into at most ``max_parts`` parts of ``max_bytes - prefix`` bytes.

    Text that does not fit in ``max_parts`` parts is cut and ends with "...".
    """
    budget = max(max_bytes - prefix, MIN_BUDGET)
    clean = _WS.sub(" ", text or "").strip()
    if not clean:
        return []

    parts: list[str] = []
    current = ""
    for word in clean.split(" "):
        candidate = f"{current} {word}" if current else word
        if blen(candidate) <= budget:
            current = candidate
            continue
        if current:
            parts.append(current)
            current = ""
        pieces = _hard_split(word, budget)
        parts.extend(pieces[:-1])
        current = pieces[-1]
        if len(parts) > max_parts:
            break
    if current:
        parts.append(current)

    if len(parts) > max_parts:
        parts = parts[:max_parts]
        parts[-1] = _truncate_with_ellipsis(parts[-1], budget)
    return parts


ANSWER_ELLIPSIS = "…"
# A sentence end ("." "!" "?" then a space), not "3.5" or "U.S.A" mid-word.
_SENTENCE_END = re.compile(r"(?<=[^\s.][.!?])(?=\s)")
SENTENCE_MIN_CHARS = 40
SENTENCE_MIN_SHARE = 0.55


def cap_answer(text: str, *, max_chars: int, max_bytes: int | None = None) -> str:
    """Trim an LLM answer to ``max_chars`` characters (and ``max_bytes`` UTF-8
    bytes, when given): at the last sentence end that fits when that keeps
    most of the room, else at the last word boundary.

    "…" is added only when something was cut, and counts toward both caps.
    A single word longer than the cap is cut at a safe point (never inside an
    emoji or a UTF-8 sequence).
    """
    clean = _WS.sub(" ", text or "").strip()
    if len(clean) <= max_chars and (max_bytes is None or blen(clean) <= max_bytes):
        return clean
    cut = min(max_chars - len(ANSWER_ELLIPSIS), len(clean))
    if max_bytes is not None:
        cut = min(cut, _safe_cut(clean, max_bytes - blen(ANSWER_ELLIPSIS)))
    cut = max(_back_off(clean, cut), 1)
    # Whole sentences when they fill most of the room: "A. B." reads better
    # than "A. B. C is th…".
    ends = [m.end() for m in _SENTENCE_END.finditer(clean[: cut + 1])]
    if ends and ends[-1] >= max(SENTENCE_MIN_CHARS, cut * SENTENCE_MIN_SHARE):
        return clean[: ends[-1]]
    head = clean[:cut]
    if clean[cut] != " ":
        space = head.rfind(" ")
        if space > 0:
            head = head[:space]
    head = head.rstrip(" ,;:-") or clean[:cut]
    return head + ANSWER_ELLIPSIS
