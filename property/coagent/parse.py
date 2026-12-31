"""Rule-based parsing of co-agent rental posts written in Thai and English.

Each extractor returns ``None`` when the post does not say, so the matcher can
tell "unknown" from "no". Rules only, no model call: the results are
repeatable, free to run and testable offline. Posts that the rules cannot read
come back with ``None`` fields rather than a guess.
"""

from __future__ import annotations

import re

from property.coagent.models import Listing, PostKind, Request

# --- contact details (PDPA: never kept or shown) ---------------------------------

# Up to three separators may sit between two digits. The last three digits are written
# together, so a date or opening hours followed by a price is not taken for a number.
_GAP = r"[\s.()–—-]{0,3}"
# "01.02.25 8500": a date (or its month and year) and then another number, no phone.
_DATE = r"(?:0?[1-9][.-](?:0?[1-9]|1[0-2])|(?<=\d[.-])0[1-9])[.-](?:\d{4}|\d{2})\s[\s()–—-]*\d"
# Other countries' numbers vary in length: stop where a Thai number starts after a space.
_ABROAD_GAP = rf"(?!\s+0\d{{1,2}}[\s.-]?\d{{3}}[\s.-]?\d{{3,4}}(?!\d)){_GAP}"
_PHONE = re.compile(
    r"(?<!\d)(?:"
    rf"(?:\+\s?66{_GAP}(?:0{_GAP})?|(?!{_DATE})[0๐]{_GAP}|66)"
    rf"[1-9๑-๙](?:{_GAP}\d){{4,5}}{_GAP}\d{{3}}|"
    # 66 without "+" can be a soi (Sukhumvit 66), so the rest must be grouped like a phone.
    rf"66{_GAP}(?:0{_GAP})?(?:[689]\d|2)[\s.-]?\d{{3}}[\s.-]?\d{{4}}|"
    rf"\+\s?\d{{1,3}}(?:{_ABROAD_GAP}\d){{4,9}}{_ABROAD_GAP}\d{{3}}|"
    r"0\d(?P<sep>[ .-])\d\d(?:(?P=sep)\d\d){3}"  # written in pairs
    r")(?!\d)"
)
_LINE_URL = re.compile(
    r"(?:https?://)?(?<![a-z])(?:line\.(?:me|naver\.jp)|lin\.ee)/[^\s\u0e00-\u0e7f]+",
    re.IGNORECASE,
)
# "The Line" (เดอะไลน์) is a condo brand, so there it needs "ID" or a colon to count as a
# contact.
_LINE_ID = re.compile(
    r"(?:(?<![a-z])(?<!the )line|(?<!เดอะ)(?<!เดอะ )ไลน์|ไอดี|"
    r"(?:(?<![a-z])line|ไลน์)(?=\s*(?:id(?![a-z])|ไอดี|[:：=])))"
    r"(?:[^\w,\n]{0,6}(?:(?:id|oa|official|whats\s?app|wechat)(?![a-z])|"
    r"ไอดี|ไลน์|ส่วนตัว|ได้เลย|ได้ที่|มาที่|ที่|คือ))*"
    r"[^\w,\n]{0,6}\s*[a-z0-9._-]{3,}",
    re.IGNORECASE,
)
# Thai runs on without spaces (ทัก@name); only a Latin letter before "@" means an email.
_HANDLE = re.compile(r"(?<![a-z0-9_.])@[a-z0-9][a-z0-9._-]{2,}", re.IGNORECASE)
_NOT_HANDLE = re.compile(r"\d+k?(?:-\d+k?)?|bts|mrt|arl", re.IGNORECASE)


def _hide_handle(found: re.Match[str]) -> str:
    """Hide a bare ``@name``, but keep "@Ratchada" (a place) and "@15000" (a price)."""
    name = found.group(0)[1:].rstrip("._-")
    if _NOT_HANDLE.fullmatch(name):
        return found.group(0)
    start = found.start() + 1
    for pattern in _AREA_PATTERNS.values():
        # Look past the first word: a place can have two ("@Phrom Phong").
        place = pattern.match(found.string, start) if pattern else None
        if place and place.end() >= start + len(name):
            return found.group(0)
    return "[ไลน์ถูกซ่อน]"


def redact(text: str) -> str:
    """Hide phone numbers and LINE IDs, so a shown or stored post carries no contact."""
    # Phones first: "Line: 081 234 5678" would otherwise lose only its first group.
    text = _PHONE.sub("[เบอร์ถูกซ่อน]", text)
    text = _LINE_URL.sub("[ไลน์ถูกซ่อน]", text)
    text = _LINE_ID.sub("[ไลน์ถูกซ่อน]", text)
    return _HANDLE.sub(_hide_handle, text)


# --- kind of post ----------------------------------------------------------------

_REQUEST_WORDS = re.compile(
    r"ตามหา|หาห้อง|หาคอนโด|ต้องการเช่า|ต้องการห้อง|ลูกค้า\S{0,8}?(?:หา|ต้องการ|มองหา)|มองหา|งบ|"
    r"looking\s+for|want(?:ed)?\s+to\s+rent|budget|\bwtr\b|needs?\s+(?:a\s+)?(?:room|condo|unit)",
    re.IGNORECASE,
)
_LISTING_WORDS = re.compile(
    r"ให้เช่า|ปล่อยเช่า|for\s+rent|ห้องว่าง|ว่างพร้อมอยู่|พร้อมเข้าอยู่|\bavailable\b|รับ\s*co|"
    r"co[\s-]?agent\s*(?:welcome|ok)|เจ้าของปล่อย|ค่าเช่า",
    re.IGNORECASE,
)


def classify(text: str) -> PostKind:
    """Tell a room on offer from a tenant's request by the words the post uses."""
    wants = len(_REQUEST_WORDS.findall(text))
    offers = len(_LISTING_WORDS.findall(text))
    if wants > offers:
        return PostKind.REQUEST
    if offers > wants:
        return PostKind.LISTING
    return PostKind.UNKNOWN


# --- size, floor, bedrooms --------------------------------------------------------

_SIZE = re.compile(
    r"(?P<v>\d+(?:\.\d+)?)\s*(?:ตร\.?\s*ม\.?|ตรม\.?|ตารางเมตร|sq\.?\s*m\.?|sqm|m2|m²)",
    re.IGNORECASE,
)
_FLOOR = re.compile(
    r"(?:ชั้น(?:ที่)?|floor|fl\.?)\s*(?P<v>\d{1,2})(?!\d)|(?P<w>\d{1,2})\s*(?:st|nd|rd|th)\s*(?:floor|fl)",
    re.IGNORECASE,
)
_BEDROOMS = re.compile(
    r"(?P<v>\d)\s*(?:ห้องนอน|นอน|bed(?:room)?s?\b|br\b|bd\b|b\s*\d\s*b\b)|ห้องนอน\s*(?P<w>\d)(?!\d)",
    re.IGNORECASE,
)
_STUDIO = re.compile(r"studio|สตูดิโอ", re.IGNORECASE)


def parse_size(text: str) -> float | None:
    found = _SIZE.search(text)
    return float(found.group("v")) if found else None


def parse_floor(text: str) -> int | None:
    found = _FLOOR.search(text)
    if not found:
        return None
    return int(found.group("v") or found.group("w"))


def parse_bedrooms(text: str) -> int | None:
    """Number of bedrooms; a studio counts as 0."""
    found = _BEDROOMS.search(text)
    if found:
        return int(found.group("v") or found.group("w"))
    return 0 if _STUDIO.search(text) else None


# --- money -----------------------------------------------------------------------

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_UNIT = r"k(?![a-z])|พัน|หมื่น"
_PRE = (
    r"฿|ราคา|ค่าเช่า|เช่า|งบ(?:ประมาณ)?|ไม่เกิน|budget|rent(?:al)?|price|max|under|up\s*to"
)
_SEP = r"-|–|~|ถึง|to"
_MONEY = re.compile(
    rf"(?:(?P<pre>{_PRE})\s*[:：]?\s*)?"
    rf"(?P<a>{_NUM})\s*(?P<au>{_UNIT})?"
    rf"(?:\s*(?:{_SEP})\s*(?P<b>{_NUM})\s*(?P<bu>{_UNIT})?)?"
    r"\s*(?P<post>บาท|฿|baht|thb|\.-|/\s*(?:เดือน|month|mo\b))?",
    re.IGNORECASE,
)
_NOT_RENT = re.compile(r"มัดจำ|ประกัน|deposit|ล่วงหน้า|advance", re.IGNORECASE)
_MULTIPLIER = {"k": 1_000, "พัน": 1_000, "หมื่น": 10_000}
_RENT_MIN, _RENT_MAX = 1_000, 1_000_000


def _amount(number: str, unit: str | None) -> int:
    return round(
        float(number.replace(",", "")) * _MULTIPLIER.get((unit or "").lower(), 1)
    )


def _blank(text: str, pattern: re.Pattern[str]) -> str:
    """Overwrite matches with spaces, keeping every other position where it was."""
    return pattern.sub(lambda m: " " * len(m.group(0)), text)


def parse_money(text: str) -> tuple[int, int] | None:
    """Monthly rent in baht as (low, high); one amount gives low == high.

    Phone numbers, sizes and floors are taken out first. An amount counts only
    with a money word or unit around it (or a thousands comma), and a deposit is
    skipped. The first amount with a rent word wins over other amounts.
    """
    for noise in (_PHONE, _SIZE, _FLOOR):
        text = _blank(text, noise)
    found: list[tuple[int, int, bool]] = []
    for m in _MONEY.finditer(text):
        a, b = m.group("a"), m.group("b")
        au, bu = m.group("au"), m.group("bu")
        strong = bool(m.group("pre") or m.group("post"))
        if not (strong or au or bu or "," in a):
            continue
        if _NOT_RENT.search(text[max(0, m.start() - 12) : m.start()]):
            continue
        low = _amount(a, au or bu)
        high = _amount(b, bu or au) if b else low
        low, high = min(low, high), max(low, high)
        if _RENT_MIN <= low and high <= _RENT_MAX:
            found.append((low, high, strong))
    if not found:
        return None
    low, high, _ = next((f for f in found if f[2]), found[0])
    return low, high


# --- pets ------------------------------------------------------------------------

_NO_PETS = re.compile(
    r"ห้ามเลี้ยง(?:สัตว์|หมา|แมว|สุนัข)|ไม่รับสัตว์เลี้ยง|ไม่อนุญาตให้เลี้ยงสัตว์|เลี้ยงสัตว์ไม่ได้|no\s+pets?\b|"
    r"pets?\s+not\s+allowed|non[\s-]?pet",
    re.IGNORECASE,
)
_PETS = re.compile(
    r"เลี้ยงสัตว์ได้|รับสัตว์เลี้ยง|pet[\s-]?friendly|pets?\s+(?:ok|allowed|welcome)|มีสัตว์เลี้ยง|"
    r"มี(?:น้อง)?(?:หมา|แมว|สุนัข)|เลี้ยง(?:หมา|แมว|สุนัข)|(?:has|with)\s+(?:a\s+)?(?:dog|cat)",
    re.IGNORECASE,
)


def parse_pets(text: str) -> bool | None:
    """For a room: pets allowed. For a request: the tenant has a pet."""
    if _NO_PETS.search(text):
        return False
    return True if _PETS.search(text) else None


# --- where -----------------------------------------------------------------------

# Canonical name -> (Thai spellings, English spellings). Thai is matched with spaces
# removed; English as whole words. Short Thai words that occur inside other words
# (e.g. นานา in นานาชาติ) are left out.
_AREAS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "on nut": (("อ่อนนุช",), ("on nut", "onnut")),
    "phra khanong": (("พระโขนง",), ("phra khanong",)),
    "ekkamai": (("เอกมัย",), ("ekkamai", "ekamai")),
    "thong lo": (("ทองหล่อ",), ("thong lo", "thonglor", "thong lor")),
    "phrom phong": (("พร้อมพงษ์",), ("phrom phong", "phromphong")),
    "asok": (("อโศก",), ("asok", "asoke")),
    "nana": ((), ("nana",)),
    "ploenchit": (("เพลินจิต",), ("ploenchit", "phloen chit")),
    "chit lom": (("ชิดลม",), ("chit lom", "chidlom")),
    "siam": (("สยาม",), ("siam",)),
    "ratchathewi": (("ราชเทวี",), ("ratchathewi",)),
    "phaya thai": (("พญาไท",), ("phaya thai", "phayathai")),
    "victory monument": (("อนุสาวรีย์ชัย",), ("victory monument",)),
    "ari": (("อารีย์",), ("ari",)),
    "saphan khwai": (("สะพานควาย",), ("saphan khwai", "saphan kwai")),
    "mo chit": (("หมอชิต",), ("mo chit", "mochit")),
    "chatuchak": (("จตุจักร",), ("chatuchak",)),
    "lat phrao": (("ลาดพร้าว",), ("lat phrao", "ladprao", "lad phrao")),
    "ratchada": (("รัชดา",), ("ratchada", "ratchadaphisek")),
    "huai khwang": (("ห้วยขวาง",), ("huai khwang", "huay kwang")),
    "rama 9": (("พระราม9",), ("rama 9", "rama9", "rama ix")),
    "phetchaburi": (("เพชรบุรี",), ("phetchaburi",)),
    "sukhumvit": (("สุขุมวิท",), ("sukhumvit",)),
    "silom": (("สีลม",), ("silom",)),
    "sathorn": (("สาทร",), ("sathorn", "sathon")),
    "sala daeng": (("ศาลาแดง",), ("sala daeng",)),
    "chong nonsi": (("ช่องนนทรี",), ("chong nonsi",)),
    "saphan taksin": (("สะพานตากสิน",), ("saphan taksin",)),
    "udom suk": (("อุดมสุข",), ("udom suk", "udomsuk")),
    "bang na": (("บางนา",), ("bang na", "bangna")),
    "bearing": (("แบริ่ง",), ("bearing",)),
    "punnawithi": (("ปุณณวิถี",), ("punnawithi",)),
    "bang chak": (("บางจาก",), ("bang chak",)),
    "ratchayothin": (("รัชโยธิน",), ("ratchayothin",)),
    "kasetsart": (("เกษตรศาสตร์", "ม.เกษตร"), ("kasetsart",)),
    "bang sue": (("บางซื่อ",), ("bang sue",)),
    "tao poon": (("เตาปูน",), ("tao poon", "tao pun")),
    "wongwian yai": (("วงเวียนใหญ่",), ("wongwian yai",)),
    "charoen nakhon": (("เจริญนคร",), ("charoen nakhon",)),
    "ramkhamhaeng": (("รามคำแหง",), ("ramkhamhaeng",)),
    "bang kapi": (("บางกะปิ",), ("bang kapi",)),
    "rattanathibet": (("รัตนาธิเบศร์",), ("rattanathibet",)),
}


def _english_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    """Whole-word match for English spellings; a space in a spelling may be missing or doubled."""
    if not words:
        return None
    flexible = (r"\s*".join(re.escape(part) for part in word.split()) for word in words)
    return re.compile(
        "|".join(f"(?<![a-z]){body}(?![a-z])" for body in flexible),
        re.IGNORECASE,
    )


# Canonical area names, the only values the AI may answer with.
AREA_NAMES: tuple[str, ...] = tuple(sorted(_AREAS))

_AREA_PATTERNS = {
    name: _english_pattern(english) for name, (_thai, english) in _AREAS.items()
}


def parse_areas(text: str) -> frozenset[str]:
    """Bangkok areas and stations the post names, as canonical English names."""
    compact = re.sub(r"\s+", "", text)
    found = set()
    for name, (thai, _english) in _AREAS.items():
        english = _AREA_PATTERNS[name]
        if any(word in compact for word in thai) or (english and english.search(text)):
            found.add(name)
    return frozenset(found)


_PROJECT = re.compile(
    r"(?:คอนโด|condo(?:minium)?|โครงการ|project)\s*[:：]?\s*(?P<name>[^\n,/|()]{2,60})",
    re.IGNORECASE,
)
_PROJECT_END = re.compile(
    r"ชั้น|ขนาด|ราคา|ค่าเช่า|ให้เช่า|ปล่อยเช่า|ใกล้|ติด|แถว|ย่าน|งบ|ไม่เกิน|ห้องนอน|สตูดิโอ|"
    r"\b(?:bts|mrt|arl|near|floor|fl\.|budget|for\s+rent|studio)\b|"
    r"\d+(?:\.\d+)?\s*(?:ตร|sq|sqm|bed|br\b|ห้อง)|฿|\d{1,3},\d{3}|\d+\s*k\b|[^\w\s.&'-]",
    re.IGNORECASE,
)


def parse_project(text: str) -> str | None:
    """The building's name, taken from the words after คอนโด / condo / โครงการ."""
    found = _PROJECT.search(text)
    if not found:
        return None
    name = found.group("name")
    end = _PROJECT_END.search(name)
    if end:
        name = name[: end.start()]
    name = name.strip(" \t:-–.")
    return name if len(name) >= 2 else None


def same_project(a: str, b: str) -> bool:
    """Same building, ignoring case, spaces and punctuation; a short name can sit inside a longer one."""
    x, y = (re.sub(r"[\W_]+", "", s.lower()) for s in (a, b))
    if not x or not y:
        return False
    short, long = sorted((x, y), key=len)
    return short == long or (len(short) >= 6 and short in long)


# --- whole post ------------------------------------------------------------------


def parse_post(
    text: str, source: str, kind: PostKind | None = None
) -> Listing | Request | None:
    """Read one post. ``None`` when it is neither a room nor a request (pass ``kind`` to force one)."""
    kind = kind or classify(text)
    money = parse_money(text)
    shown = redact(text.strip())
    if kind is PostKind.LISTING:
        return Listing(
            source=source,
            text=shown,
            price_thb=money[0] if money else None,
            size_sqm=parse_size(text),
            bedrooms=parse_bedrooms(text),
            floor=parse_floor(text),
            project=parse_project(shown),
            areas=parse_areas(text),
            pets=parse_pets(text),
        )
    if kind is PostKind.REQUEST:
        return Request(
            source=source,
            text=shown,
            budget_min_thb=money[0] if money and money[0] != money[1] else None,
            budget_max_thb=money[1] if money else None,
            bedrooms=parse_bedrooms(text),
            size_min_sqm=parse_size(text),
            project=parse_project(shown),
            areas=parse_areas(text),
            pets=parse_pets(text),
        )
    return None
