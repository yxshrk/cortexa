"""Split a document into passages, so a search can find and return the part
that matters instead of the whole document."""
from __future__ import annotations

import re

TARGET_CHARS = 1200  # about 300 tokens: a few paragraphs, or a short Slack thread
MAX_CHUNKS = 100  # longer documents are cut off here, at about 120,000 characters


def split(text: str) -> list[str]:
    """Passages of at most ``TARGET_CHARS``, made of whole paragraphs where they
    fit, else whole sentences, else whole words."""
    chunks: list[str] = []
    current = ""
    for piece in _pieces(text):
        joined = f"{current}\n\n{piece}" if current else piece
        if len(joined) <= TARGET_CHARS:
            current = joined
            continue
        chunks.append(current)
        current = piece
    return [c for c in [*chunks, current] if c][:MAX_CHUNKS]


def _pieces(text: str) -> list[str]:
    out = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        while len(paragraph) > TARGET_CHARS:
            window = paragraph[:TARGET_CHARS]
            ends = [m.end() for m in re.finditer(r"[.!?]\s|\n", window)]
            cut = ends[-1] if ends and ends[-1] > TARGET_CHARS // 2 else window.rfind(" ") + 1
            cut = cut if cut > TARGET_CHARS // 2 else TARGET_CHARS
            out.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph:
            out.append(paragraph)
    return out
