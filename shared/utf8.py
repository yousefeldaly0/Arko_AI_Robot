"""shared/utf8.py - small text helpers (Arabic safe)."""


def utf8_truncate(s: str, max_bytes: int) -> str:
    """Cut a string to at most max_bytes of UTF-8 without splitting a character."""
    data = s.encode("utf-8")
    if len(data) <= max_bytes:
        return s
    return data[:max_bytes].decode("utf-8", errors="ignore")


def is_arabic_char(c: str) -> bool:
    o = ord(c)
    return (0x0600 <= o <= 0x06FF or 0x0750 <= o <= 0x077F or 0x08A0 <= o <= 0x08FF
            or 0xFB50 <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF)


def is_latin_letter(c: str) -> bool:
    return ("a" <= c <= "z") or ("A" <= c <= "Z")


def is_mostly_arabic(s: str) -> bool:
    """True when the text contains more Arabic-script letters than Latin letters."""
    arabic = sum(1 for c in s if is_arabic_char(c))
    latin = sum(1 for c in s if is_latin_letter(c))
    return arabic > latin
