"""services/arabic_text.py — search that ignores the usual spelling differences of Arabic typing."""

import html
import re

_MARKS = re.compile(r"[\u0640\u064b-\u065f\u0670\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SAME = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ة": "ه",
        "ؤ": "و",
        "ئ": "ي",
        **{d: str(i) for i, d in enumerate("٠١٢٣٤٥٦٧٨٩")},
    }
)


def plain(body):
    """Text of a letter body without tags and embedded pictures."""
    text = re.sub(r"data:image/[^\"')\s]+", "", body or "")
    text = re.sub(r"<(style|script)\b.*?</\1>", " ", text, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\xa0", " ")).strip()


def normalize(text):
    return re.sub(r"\s+", " ", _MARKS.sub("", text or "").translate(_SAME)).strip().lower()


def snippet(text, query, around=45):
    """The words around the first match, or None. `query` is already normalised."""
    words = query.split()
    folded = _MARKS.sub("", text).translate(_SAME).lower()
    if not words or not all(w in folded for w in words):
        return None
    at = folded.find(query)
    if at < 0:
        at = folded.find(words[0])
    clean = _MARKS.sub("", text)  # same length as `folded`
    start, end = max(0, at - around), min(len(clean), at + len(query) + around)
    return ("…" if start else "") + clean[start:end].strip() + ("…" if end < len(clean) else "")
