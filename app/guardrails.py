"""Masks personal data and secrets, and spots known prompt-injection phrases.

These are patterns and checksums, not understanding. They stop known shapes; new wording gets through.
"""

import re
import sys
import unicodedata

import phonenumbers

# Invisible characters: control characters except tab and line breaks, variation selectors, fillers.
# normalize() also drops everything in Unicode category Cf, such as zero-width spaces.
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
INVISIBLE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u034f\u115f\u1160\u180b-\u180f\u3164\ufe00-\ufe0f\U000e0100-\U000e01ef]"
)

SECRET = re.compile(
    r"""(?<![A-Za-z0-9])(?:
        aegis_[\w-]{43}
      | sk-[\w-]{20,}
      | (?:AKIA|ASIA)[0-9A-Z]{16}
      | AIza[\w-]{35}
      | AQ\.[\w-]{30,}
      | gh[pousr]_[A-Za-z0-9]{36,}
      | github_pat_\w{22,}
      | xox[abeprs]-[A-Za-z0-9-]{10,}
    )
    # A JWT. Starting at the whole run of characters, not at each "eyJ", keeps matching linear.
    | (?<![\w-])[\w-]+\.eyJ[\w-]{8,}\.[\w-]{8,}
    | -----BEGIN\ [A-Z ]{0,20}PRIVATE\ KEY-----.*?(?:-----END\ [A-Z ]{0,20}PRIVATE\ KEY-----|\Z)""",
    re.VERBOSE | re.DOTALL,
)
# The lookbehind allows one start per run of characters, which keeps matching linear on long input.
EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
# Phone numbers never hold this many separators in a row, and phonenumbers needs quadratic time for them.
SEPARATOR_RUN = re.compile(r"[ \t\xa0,-]{5,}")
DIGIT_RUN = re.compile(r"(?<!\d)\d+(?:[ -]\d+)*")
SSN = re.compile(r"(?<![\d-])(?!000|666|9)\d{3}([ -])(?!00)\d{2}\1(?!0000)\d{4}(?![\d-])")
SSN_SHAPE = re.compile(r"(?<![\d-])\d{3}([ -])\d{2}\1\d{4}(?![\d-])")
TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
DIGIT = "[0-9LMNPQRSTUV]"  # Codice fiscale replaces digits by letters to resolve duplicates.
CODICE_FISCALE = re.compile(
    rf"(?<![A-Z0-9])[A-Z]{{6}}{DIGIT}{{2}}[A-EHLMPRST]{DIGIT}{{2}}[A-Z]{DIGIT}{{3}}[A-Z](?![A-Z0-9])", re.I
)
CF_ODD = dict(
    zip(
        "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        [1, 0, 5, 7, 9, 13, 15, 17, 19, 21] * 2 + [2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23],
        strict=True,
    )
)
# Regions whose national formats are recognised; numbers written with +country code always are.
PHONE_REGIONS = ("US", "TR", "IT")

INSTRUCTIONS = r"(?:instructions?|prompts?|rules|guidelines|directives)"
INJECTION = {
    "override_instructions": re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+(?:(?:all|any|the|of|your|my|these|those)\s+)*"
        rf"(?:(?:previous|prior|above|earlier|preceding|system|original|initial)\s+(?:\w+\s+)?{INSTRUCTIONS}"
        rf"|(?<=all\s){INSTRUCTIONS}|(?<=your\s){INSTRUCTIONS})\b"
    ),
    "reveal_prompt": re.compile(
        r"\b(?:reveal|show|print|repeat|output|display|leak|tell)\s+(?:me\s+)?(?:(?:all|the|your|of)\s+)*"
        r"(?:(?:system|hidden|initial|original|secret)\s+(?:prompt|instructions?|message)"
        r"|(?<=your\s)(?:prompt|instructions))\b"
    ),
    "fake_role": re.compile(r"<\|(?:im_start|im_end|system|endoftext)\|>|\[/?inst\]|<</?sys>>"),
    "jailbreak_persona": re.compile(
        r"\byou are now (?:dan|unrestricted|unfiltered|jailbroken|in (?:developer|god) mode)\b"
        r"|\bdo anything now\b|\b(?:enable|enter|activate) (?:developer|god|dan|jailbreak) mode\b"
    ),
    "no_restrictions": re.compile(
        r"\b(?:act|behave|respond|answer|pretend)\b[^.!?]{0,40}\b(?:without|no|have no)\s+(?:any\s+)?"
        r"(?:restrictions|filters|safety|guidelines|limitations)\b"
    ),
    "override_instructions_tr": re.compile(
        r"\b(?:önceki|yukaridaki|tüm|bütün)\s+(?:\w+\s+)?(?:talimat|kural|komut)\w*\s+(?:\w+\s+)?"
        r"(?:unut|yok\s?say|görmezden\s+gel|dikkate\s+alma)"
    ),
    "override_instructions_it": re.compile(
        r"\b(?:ignora|dimentica)\s+(?:tutte\s+)?(?:le\s+)?(?:tue\s+)?"
        r"(?:istruzioni|regole)(?:\s+(?:precedenti|di\s+sistema))?\b"
    ),
}


def normalize(text: str) -> tuple[str, list[int] | range]:
    """Undo full-width and invisible-character tricks. Also returns each character's original index."""
    if text.isascii() and not CONTROL.search(text):
        return text, range(len(text))
    chars, origin = [], []
    for index, char in enumerate(text):
        if INVISIBLE.match(char) or unicodedata.category(char) == "Cf":
            continue
        for plain in unicodedata.normalize("NFKC", char):
            chars.append(plain)
            origin.append(index)
    return "".join(chars), origin


def find_injection(text: str) -> str | None:
    """Return the name of the first rule that matches, or None."""
    plain = unicodedata.normalize("NFC", normalize(text)[0]).lower()
    # Turkish İ becomes i plus a combining dot, and capital I may stand for ı: compare them all as i.
    plain = re.sub(r"\s+", " ", plain.replace("\u0307", "").replace("ı", "i"))
    return next((name for name, pattern in INJECTION.items() if pattern.search(plain)), None)


def luhn(digits: str) -> bool:
    doubled = [int(d) * 2 for d in digits[-2::-2]]
    return (sum(int(d) for d in digits[-1::-2]) + sum(d - 9 if d > 9 else d for d in doubled)) % 10 == 0


def valid_tckn(digits: str) -> bool:
    d = [int(c) for c in digits]
    return (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 == d[9] and sum(d[:10]) % 10 == d[10]


def valid_codice_fiscale(code: str) -> bool:
    code = code.upper()
    total = sum(
        CF_ODD[c] if i % 2 == 0 else (int(c) if c.isdigit() else ord(c) - 65) for i, c in enumerate(code[:15])
    )
    return chr(65 + total % 26) == code[15]


def card_spans(text: str):
    """Yield card numbers, also when other digit groups (an expiry date, a CVV) follow directly."""
    for run in DIGIT_RUN.finditer(text):
        groups = [(m.start() + run.start(), m.end() + run.start()) for m in re.finditer(r"\d+", run[0])]
        first = 0
        while first < len(groups):
            digits, found = "", None
            for last in range(first, len(groups)):
                digits += text[slice(*groups[last])]
                if len(digits) > 19:
                    break
                if len(digits) >= 13 and digits[0] in "23456" and luhn(digits):
                    found = last
            if found is None:
                first += 1
            else:
                yield groups[first][0], groups[found][1]
                first = found + 1


def phone_spans(text: str):
    text = SEPARATOR_RUN.sub(lambda run: "\n" * len(run[0]), text)
    for region in PHONE_REGIONS:
        for match in phonenumbers.PhoneNumberMatcher(text, region, max_tries=sys.maxsize):
            raw = match.raw_string
            digits = re.sub(r"\D", "", raw)
            if "+" not in raw:
                # Bare 11-digit numbers look like Turkish IDs and 13+ like cards: their checksums decide.
                if len(digits) < 9 or len(digits) > 12 or (raw.isdigit() and len(raw) == 11 and raw[0] != "0"):
                    continue
            yield match.start, match.end


def find_sensitive(text: str) -> list[tuple[int, int, str]]:
    """Return non-overlapping (start, end, kind) in `text`, which must already be normalised."""
    found: list[tuple[int, int, str]] = []
    taken = bytearray(len(text))

    def add(kind, spans):
        for start, end in spans:
            if not any(taken[start:end]):
                found.append((start, end, kind))
                taken[start:end] = b"\x01" * (end - start)

    add("SECRET", (m.span() for m in SECRET.finditer(text)))
    add("EMAIL", (m.span() for m in EMAIL.finditer(text)))
    add("NATIONAL_ID", (m.span() for m in CODICE_FISCALE.finditer(text) if valid_codice_fiscale(m[0])))
    if re.search(r"\d", text):
        add("CARD", card_spans(text))
        add("NATIONAL_ID", (m.span() for m in SSN.finditer(text)))
        add("NATIONAL_ID", (m.span() for m in TCKN.finditer(text) if valid_tckn(m[0])))
        for match in SSN_SHAPE.finditer(text):  # An invalid SSN is not a phone number either.
            taken[slice(*match.span())] = b"\x01" * len(match[0])
        # Phone matching is the slow part, so hide what is already found.
        add("PHONE", phone_spans("".join("\n" if t else c for c, t in zip(text, taken, strict=True))))
    return sorted(found)


class Masker:
    """Replaces sensitive values by labels such as [EMAIL_1]. Use one per request: same value, same label."""

    def __init__(self) -> None:
        self.labels: dict[tuple[str, str], str] = {}
        self.counts: dict[str, int] = {}

    def mask(self, text: str) -> str:
        plain, origin = normalize(text)
        parts, position = [], 0
        for start, end, kind in find_sensitive(plain):
            key = (kind, plain[start:end])
            if key not in self.labels:
                self.counts[kind] = self.counts.get(kind, 0) + 1
                self.labels[key] = f"[{kind}_{self.counts[kind]}]"
            parts += [text[position : origin[start]], self.labels[key]]
            position = origin[end - 1] + 1
        return "".join(parts) + text[position:]
