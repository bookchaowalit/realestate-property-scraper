"""What the LINE OA answers: one agent's message in, one Thai reply out.

Pure logic over a ``Store``; ``line_bot`` handles LINE's webhook and sending.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace

from property.coagent.match import Match, match_one
from property.coagent.models import Listing, PostKind, Request
from property.coagent.parse import parse_post, redact
from property.coagent.store import Post, Store

MAX_REPLY = 4_900  # LINE allows 5,000 characters in one text message
LIMIT = 5
LIST_LIMIT = 10

HELP = """ส่งโพสต์มาได้เลย ระบบแยกให้เองว่าเป็นห้องว่างหรือความต้องการลูกค้า แล้วจับคู่ให้
• โพสต์ห้องว่าง: บันทึกห้อง แล้วบอกว่าตรงกับลูกค้าคนไหน
• ความต้องการลูกค้า: บันทึก แล้วส่งห้องที่ตรงที่สุด 5 ห้อง
• ส่งเป็นรูปก็ได้ (รูปประกาศหรือแคปหน้าจอ) AI อ่านให้
• ถ้าแยกผิด ส่งใหม่โดยขึ้นต้นว่า ห้อง: หรือ ลูกค้า:

คำสั่ง: ห้องทั้งหมด · ลูกค้าทั้งหมด · จับคู่ล่าสุด · จับคู่ #12 · ดู #12 · ลบ #12 · ลบทั้งหมด ยืนยัน · วิธีใช้
หรือกดเมนูด้านล่างแชท

เบอร์โทรและไลน์ในโพสต์ถูกซ่อนก่อนบันทึก โพสต์ของคุณมีแค่คุณที่เห็น และถูกลบเองหลัง {days} วัน
โพสต์ที่ระบบอ่านเองไม่ได้และรูป จะส่งให้ AI (OpenAI) ช่วยอ่าน โดยไม่ให้เก็บไว้"""

_FORCE = re.compile(r"^\s*(?P<word>ห้อง|ลูกค้า)\s*[:：]\s*", re.IGNORECASE)
_DELETE = re.compile(r"^ลบ\s*#?(?P<id>\d+)$")
_MATCH = re.compile(r"^(?:จับคู่|match)\s*#?(?P<id>\d+)$", re.IGNORECASE)
_LIST_ROOMS = {"ห้องทั้งหมด", "ห้อง", "rooms"}
_LIST_WANTS = {"ลูกค้าทั้งหมด", "ความต้องการทั้งหมด", "ลูกค้า", "requests"}
_HELP_WORDS = {"วิธีใช้", "help", "?", "เมนู", "menu"}
_FORGET = "ลบทั้งหมด ยืนยัน"
_SHOW = re.compile(r"^(?:ดู|show)\s*#?(?P<id>\d+)$", re.IGNORECASE)
_LATEST = {"จับคู่ล่าสุด", "ล่าสุด", "latest"}
_IMAGE_WORDS = {"ส่งรูป", "ส่งรูปโพสต์"}


def _bedrooms(n: int | None) -> str | None:
    if n is None:
        return None
    return "สตูดิโอ" if n == 0 else f"{n} ห้องนอน"


def describe(post: Post) -> str:
    """One line with what was read from a post."""
    parts: list[str | None]
    if isinstance(post, Listing):
        parts = [
            post.project,
            f"{post.price_thb:,} บาท" if post.price_thb else None,
            _bedrooms(post.bedrooms),
            f"{post.size_sqm:g} ตร.ม." if post.size_sqm else None,
            f"ชั้น {post.floor}" if post.floor else None,
            ", ".join(sorted(post.areas)) or None,
            {True: "เลี้ยงสัตว์ได้", False: "ห้ามเลี้ยงสัตว์", None: None}[post.pets],
        ]
    else:
        low, high = post.budget_min_thb, post.budget_max_thb
        budget = None
        if high and low:
            budget = f"งบ {low:,}-{high:,} บาท"
        elif high:
            budget = f"งบไม่เกิน {high:,} บาท"
        parts = [
            budget,
            _bedrooms(post.bedrooms),
            f"อย่างน้อย {post.size_min_sqm:g} ตร.ม." if post.size_min_sqm else None,
            post.project,
            ", ".join(sorted(post.areas)) or None,
            "มีสัตว์เลี้ยง" if post.pets else None,
        ]
    shown = [p for p in parts if p]
    return " · ".join(shown) if shown else "อ่านรายละเอียดไม่ได้"


def missing(post: Post) -> list[str]:
    gaps = []
    if isinstance(post, Listing) and post.price_thb is None:
        gaps.append("ราคา")
    if isinstance(post, Request) and post.budget_max_thb is None:
        gaps.append("งบ")
    if not post.areas and not post.project:
        gaps.append("ย่านหรือโครงการ")
    return gaps


def _rooms_for(request: Request, rooms: list[Listing]) -> list[Match]:
    found = [m for m in (match_one(room, request) for room in rooms) if m]
    found.sort(key=lambda m: (-m.score, m.listing.price_thb or 0, m.listing.source))
    return found[:LIMIT]


def _wants_for(room: Listing, wants: list[Request]) -> list[Match]:
    found = [m for m in (match_one(room, want) for want in wants) if m]
    found.sort(key=lambda m: (-m.score, m.request.source))
    return found[:LIMIT]


def _match_lines(matches: list[Match], show_room: bool) -> list[str]:
    lines = []
    for rank, m in enumerate(matches, start=1):
        other: Post = m.listing if show_room else m.request
        lines.append(f"{rank}. {other.source} (คะแนน {m.score}) {describe(other)}")
        lines.append("   " + "; ".join(m.reasons))
    return lines


def _matches_for(store: Store, owner: str, post: Post) -> list[Match]:
    if isinstance(post, Listing):
        return _wants_for(post, store.requests(owner))
    return _rooms_for(post, store.listings(owner))


def _saved_text(post: Post, matches: list[Match]) -> str:
    noun = "ห้อง" if isinstance(post, Listing) else "ความต้องการ"
    lines = [f"บันทึก{noun} {post.source}: {describe(post)}"]
    gaps = missing(post)
    if gaps:
        lines.append("อ่านไม่เจอ: " + ", ".join(gaps))
    lines.append("")
    if isinstance(post, Listing):
        lines.append(f"ตรงกับลูกค้า {len(matches)} ราย" + (":" if matches else ""))
        lines += _match_lines(matches, show_room=False)
    elif matches:
        lines.append(f"ห้องที่ตรง {len(matches)} ห้อง:")
        lines += _match_lines(matches, show_room=True)
    else:
        lines.append("ยังไม่มีห้องที่ตรง ส่งโพสต์ห้องเพิ่มได้ ระบบจะเทียบให้ทุกครั้ง")
    lines.append("")
    other = "ลูกค้า" if isinstance(post, Listing) else "ห้อง"
    lines.append(f"แยกผิด? พิมพ์ ลบ {post.source} แล้วส่งใหม่โดยขึ้นต้นว่า {other}:")
    return "\n".join(lines)


def _match_text(post: Post, matches: list[Match]) -> str:
    if isinstance(post, Listing):
        lines = [f"ห้อง {post.source}: {describe(post)}"]
        lines += _match_lines(matches, show_room=False) or ["ยังไม่ตรงกับลูกค้าคนไหน"]
    else:
        lines = [f"ความต้องการ {post.source}: {describe(post)}"]
        lines += _match_lines(matches, show_room=True) or ["ยังไม่มีห้องที่ตรง"]
    return "\n".join(lines)


def _list(posts: Sequence[Post], noun: str) -> str:
    if not posts:
        return f"ยังไม่มี{noun}ที่บันทึกไว้ วางโพสต์{noun}ทั้งข้อความส่งมาได้เลย"
    latest = posts[-LIST_LIMIT:][::-1]
    lines = [f"{noun}ที่บันทึกไว้ {len(posts)} รายการ (ล่าสุดก่อน):"]
    lines += [f"{p.source} {describe(p)}" for p in latest]
    return "\n".join(lines)


def _clip(text: str) -> str:
    return text if len(text) <= MAX_REPLY else text[: MAX_REPLY - 1] + "…"


@dataclass(frozen=True)
class Reply:
    """One answer. ``text`` is always set; the rest lets LINE show it as cards.

    ``kind``: text, help, saved, match, list, show or ask_image.
    """

    text: str
    kind: str = "text"
    post: Post | None = None
    matches: tuple[Match, ...] = ()
    posts: tuple[Post, ...] = ()


Reader = Callable[[str, PostKind | None], Post | None]
"""Reads a post the rules could not (the AI): text and forced kind in, a post or ``None`` out."""


def help_text(store: Store) -> str:
    return HELP.format(days=store.keep_seconds // 86_400)


def _number(post: Post) -> int:
    return int(post.source.lstrip("#"))


def latest_post(store: Store, owner: str) -> Post | None:
    posts: list[Post] = [*store.listings(owner), *store.requests(owner)]
    return max(posts, key=_number, default=None)


def save_post(store: Store, owner: str, post: Post) -> Reply:
    """Save a post and answer with what was read and what it matches."""
    saved = store.add(owner, post)
    matches = _matches_for(store, owner, saved)
    return Reply(_clip(_saved_text(saved, matches)), "saved", saved, tuple(matches))


def _match_reply(store: Store, owner: str, post: Post) -> Reply:
    matches = _matches_for(store, owner, post)
    return Reply(_clip(_match_text(post, matches)), "match", post, tuple(matches))


def merge(rules: Post | None, ai: Post | None) -> Post | None:
    """Keep what the rules read; let the AI fill only what they missed."""
    if rules is None or ai is None:
        return rules or ai
    if type(rules) is not type(ai):
        return rules
    filled = {
        f.name: getattr(ai, f.name)
        for f in fields(rules)
        if f.name not in ("source", "text")
        and getattr(rules, f.name) in (None, frozenset())
    }
    return replace(rules, **filled)


def respond(store: Store, owner: str, text: str, reader: Reader | None = None) -> Reply:
    """Answer one text message from one agent."""
    message = text.strip()
    command = re.sub(r"\s+", " ", message).lower()

    if command in _HELP_WORDS:
        return Reply(help_text(store), "help")
    if command in _LIST_ROOMS or command in _LIST_WANTS:
        posts: list[Post] = list(
            store.listings(owner) if command in _LIST_ROOMS else store.requests(owner)
        )
        noun = "ห้อง" if command in _LIST_ROOMS else "ความต้องการ"
        shown = tuple(posts[-LIST_LIMIT:][::-1])
        return Reply(_clip(_list(posts, noun)), "list", posts=shown)
    if command == _FORGET:
        return Reply(f"ลบโพสต์ของคุณแล้ว {store.forget(owner)} รายการ")
    if command in _IMAGE_WORDS:
        return Reply(
            "ส่งรูปโพสต์ห้องหรือโพสต์ลูกค้ามาได้เลย (รูปประกาศหรือแคปหน้าจอ) "
            "AI จะอ่านแล้วบันทึกให้ กดปุ่มด้านล่างเพื่อเลือกรูปได้",
            "ask_image",
        )
    if command in _LATEST:
        newest = latest_post(store, owner)
        if newest is None:
            return Reply("ยังไม่มีโพสต์ที่บันทึกไว้ วางโพสต์ห้องหรือโพสต์ลูกค้ามาได้เลย")
        return _match_reply(store, owner, newest)
    if found := _DELETE.match(command):
        post_id = int(found.group("id"))
        deleted = store.delete(owner, post_id)
        return Reply(f"ลบ #{post_id} แล้ว" if deleted else f"ไม่พบ #{post_id}")
    for pattern in (_SHOW, _MATCH):
        if found := pattern.match(command):
            post_id = int(found.group("id"))
            post = store.get(owner, post_id)
            if post is None:
                return Reply(f"ไม่พบ #{post_id}")
            if pattern is _MATCH:
                return _match_reply(store, owner, post)
            noun = "ห้อง" if isinstance(post, Listing) else "ความต้องการ"
            full = f"{noun} {post.source}: {describe(post)}\n\n{post.text}"
            return Reply(_clip(full), "show", post)

    kind: PostKind | None = None
    forced = _FORCE.match(message)
    if forced:
        kind = PostKind.LISTING if forced.group("word") == "ห้อง" else PostKind.REQUEST
        message = message[forced.end() :]
    parsed = parse_post(message, "#new", kind)
    if reader and len(message) >= 15 and (parsed is None or missing(parsed)):
        parsed = merge(parsed, reader(redact(message), kind))
    if parsed is None:
        if len(message) < 15:
            # A short word or a dot is a greeting or a test, not a post: show how to use the bot.
            return Reply(
                "ส่งโพสต์ห้องเช่าหรือโพสต์ลูกค้าหาห้องมาทั้งข้อความได้เลย\n\n" + help_text(store),
                "help",
            )
        return Reply(
            "อ่านไม่ออกว่าเป็นห้องว่างหรือความต้องการลูกค้า "
            "ส่งใหม่โดยขึ้นต้นว่า ห้อง: หรือ ลูกค้า: (พิมพ์ วิธีใช้ เพื่อดูคำสั่ง)"
        )
    return save_post(store, owner, parsed)


def handle_text(
    store: Store, owner: str, text: str, reader: Reader | None = None
) -> str:
    """Answer one text message from one agent, as plain text."""
    return respond(store, owner, text, reader).text
