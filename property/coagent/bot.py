"""What the LINE OA answers: one agent's message in, one Thai reply out.

Pure logic over a ``Store``; ``line_bot`` handles LINE's webhook and sending.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from property.coagent.match import Match, match_one
from property.coagent.models import Listing, PostKind, Request
from property.coagent.parse import parse_post
from property.coagent.store import Post, Store

MAX_REPLY = 4_900  # LINE allows 5,000 characters in one text message
LIMIT = 5
LIST_LIMIT = 10

HELP = """ส่งโพสต์มาได้เลย ระบบแยกให้เองว่าเป็นห้องว่างหรือความต้องการลูกค้า แล้วจับคู่ให้
• โพสต์ห้องว่าง: บันทึกห้อง แล้วบอกว่าตรงกับลูกค้าคนไหน
• ความต้องการลูกค้า: บันทึก แล้วส่งห้องที่ตรงที่สุด 5 ห้อง
• ถ้าแยกผิด ส่งใหม่โดยขึ้นต้นว่า ห้อง: หรือ ลูกค้า:

คำสั่ง: ห้องทั้งหมด · ลูกค้าทั้งหมด · จับคู่ #12 · ลบ #12 · ลบทั้งหมด ยืนยัน · วิธีใช้

เบอร์โทรและไลน์ในโพสต์ถูกซ่อนก่อนบันทึก โพสต์ของคุณมีแค่คุณที่เห็น และถูกลบเองหลัง {days} วัน"""

_FORCE = re.compile(r"^\s*(?P<word>ห้อง|ลูกค้า)\s*[:：]\s*", re.IGNORECASE)
_DELETE = re.compile(r"^ลบ\s*#?(?P<id>\d+)$")
_MATCH = re.compile(r"^(?:จับคู่|match)\s*#?(?P<id>\d+)$", re.IGNORECASE)
_LIST_ROOMS = {"ห้องทั้งหมด", "ห้อง", "rooms"}
_LIST_WANTS = {"ลูกค้าทั้งหมด", "ความต้องการทั้งหมด", "ลูกค้า", "requests"}
_HELP_WORDS = {"วิธีใช้", "help", "?", "เมนู", "menu"}
_FORGET = "ลบทั้งหมด ยืนยัน"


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


def _missing(post: Post) -> list[str]:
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


def _saved_reply(store: Store, owner: str, post: Post) -> str:
    noun = "ห้อง" if isinstance(post, Listing) else "ความต้องการ"
    lines = [f"บันทึก{noun} {post.source}: {describe(post)}"]
    gaps = _missing(post)
    if gaps:
        lines.append("อ่านไม่เจอ: " + ", ".join(gaps))
    lines.append("")
    if isinstance(post, Listing):
        wants = _wants_for(post, store.requests(owner))
        lines.append(f"ตรงกับลูกค้า {len(wants)} ราย" + (":" if wants else ""))
        lines += _match_lines(wants, show_room=False)
    else:
        rooms = _rooms_for(post, store.listings(owner))
        if rooms:
            lines.append(f"ห้องที่ตรง {len(rooms)} ห้อง:")
            lines += _match_lines(rooms, show_room=True)
        else:
            lines.append("ยังไม่มีห้องที่ตรง ส่งโพสต์ห้องเพิ่มได้ ระบบจะเทียบให้ทุกครั้ง")
    lines.append("")
    other = "ลูกค้า" if isinstance(post, Listing) else "ห้อง"
    lines.append(f"แยกผิด? พิมพ์ ลบ {post.source} แล้วส่งใหม่โดยขึ้นต้นว่า {other}:")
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


def handle_text(store: Store, owner: str, text: str) -> str:
    """Answer one text message from one agent."""
    message = text.strip()
    command = re.sub(r"\s+", " ", message).lower()

    if command in _HELP_WORDS:
        return HELP.format(days=store.keep_seconds // 86_400)
    if command in _LIST_ROOMS:
        return _clip(_list(store.listings(owner), "ห้อง"))
    if command in _LIST_WANTS:
        return _clip(_list(store.requests(owner), "ความต้องการ"))
    if command == _FORGET:
        return f"ลบโพสต์ของคุณแล้ว {store.forget(owner)} รายการ"
    if found := _DELETE.match(command):
        post_id = int(found.group("id"))
        return (
            f"ลบ #{post_id} แล้ว" if store.delete(owner, post_id) else f"ไม่พบ #{post_id}"
        )
    if found := _MATCH.match(command):
        post_id = int(found.group("id"))
        post = store.get(owner, post_id)
        if post is None:
            return f"ไม่พบ #{post_id}"
        if isinstance(post, Listing):
            lines = [f"ห้อง {post.source}: {describe(post)}"]
            lines += _match_lines(
                _wants_for(post, store.requests(owner)), show_room=False
            ) or ["ยังไม่ตรงกับลูกค้าคนไหน"]
        else:
            lines = [f"ความต้องการ {post.source}: {describe(post)}"]
            lines += _match_lines(
                _rooms_for(post, store.listings(owner)), show_room=True
            ) or ["ยังไม่มีห้องที่ตรง"]
        return _clip("\n".join(lines))

    kind: PostKind | None = None
    forced = _FORCE.match(message)
    if forced:
        kind = PostKind.LISTING if forced.group("word") == "ห้อง" else PostKind.REQUEST
        message = message[forced.end() :]
    parsed = parse_post(message, "#new", kind)
    if parsed is None:
        if len(message) < 15:
            # A short word or a dot is a greeting or a test, not a post: show how to use the bot.
            return "ส่งโพสต์ห้องเช่าหรือโพสต์ลูกค้าหาห้องมาทั้งข้อความได้เลย\n\n" + HELP.format(
                days=store.keep_seconds // 86_400
            )
        return (
            "อ่านไม่ออกว่าเป็นห้องว่างหรือความต้องการลูกค้า "
            "ส่งใหม่โดยขึ้นต้นว่า ห้อง: หรือ ลูกค้า: (พิมพ์ วิธีใช้ เพื่อดูคำสั่ง)"
        )
    return _clip(_saved_reply(store, owner, store.add(owner, parsed)))
