"""LINE message objects for the bot's replies: Flex cards, Quick Reply buttons, stickers.

Every reply keeps a plain-text version (``altText``) for notifications and for
LINE versions that cannot show cards.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from property.coagent.bot import Reply, help_text, missing
from property.coagent.match import Match
from property.coagent.models import Listing
from property.coagent.store import Post, Store

Message = dict[str, Any]

GREEN = "#06C755"
NAVY = "#1F2A44"
BLUE = "#2F80ED"
GREY = "#8A94A6"
ALT_TEXT = 400  # LINE allows 1,500; notifications show far less
MAX_BUBBLES = 12  # LINE's limit for one carousel
STICKER = {"type": "sticker", "packageId": "446", "stickerId": "1988"}


def postback(label: str, command: str) -> dict[str, Any]:
    """A button that runs ``command`` and shows it in the chat as if typed."""
    return {
        "type": "postback",
        "label": label[:20],
        "data": urlencode({"q": command}),
        "displayText": command,
    }


def say(label: str, text: str) -> dict[str, Any]:
    """A button that sends ``text`` as the agent's message."""
    return {"type": "message", "label": label[:20], "text": text}


def quick_reply() -> dict[str, Any]:
    """The buttons above the keyboard: send a picture, or the main commands."""
    actions: list[dict[str, Any]] = [
        {"type": "cameraRoll", "label": "ส่งรูปโพสต์"},
        {"type": "camera", "label": "ถ่ายรูปประกาศ"},
        say("ห้องทั้งหมด", "ห้องทั้งหมด"),
        say("ลูกค้าทั้งหมด", "ลูกค้าทั้งหมด"),
        postback("จับคู่ล่าสุด", "จับคู่ล่าสุด"),
        say("วิธีใช้", "วิธีใช้"),
    ]
    return {"items": [{"type": "action", "action": a} for a in actions]}


def _text(text: str, **style: Any) -> dict[str, Any]:
    return {"type": "text", "text": text or "-", "wrap": True, **style}


def _row(label: str, value: str) -> dict[str, Any]:
    return {
        "type": "box",
        "layout": "baseline",
        "spacing": "sm",
        "contents": [
            _text(label, size="sm", color=GREY, flex=2),
            _text(value, size="sm", color=NAVY, flex=5),
        ],
    }


def _bedrooms(n: int | None) -> str | None:
    if n is None:
        return None
    return "สตูดิโอ" if n == 0 else f"{n} ห้องนอน"


def facts(post: Post) -> list[tuple[str, str]]:
    """What was read from a post, as label and value pairs."""
    pairs: list[tuple[str, str | None]]
    places = ", ".join(sorted(post.areas)) or None
    if isinstance(post, Listing):
        pairs = [
            ("โครงการ", post.project),
            ("ค่าเช่า", f"{post.price_thb:,} บาท/เดือน" if post.price_thb else None),
            ("ห้อง", _bedrooms(post.bedrooms)),
            ("ขนาด", f"{post.size_sqm:g} ตร.ม." if post.size_sqm else None),
            ("ชั้น", str(post.floor) if post.floor else None),
            ("ย่าน", places),
            ("สัตว์เลี้ยง", {True: "ได้", False: "ไม่ได้", None: None}[post.pets]),
        ]
    else:
        low, high = post.budget_min_thb, post.budget_max_thb
        budget = None
        if low and high:
            budget = f"{low:,}-{high:,} บาท"
        elif high:
            budget = f"ไม่เกิน {high:,} บาท"
        pairs = [
            ("งบ", budget),
            ("ห้อง", _bedrooms(post.bedrooms)),
            (
                "ขนาด",
                f"อย่างน้อย {post.size_min_sqm:g} ตร.ม." if post.size_min_sqm else None,
            ),
            ("โครงการ", post.project),
            ("ย่าน", places),
            ("สัตว์เลี้ยง", "มี" if post.pets else None),
        ]
    return [(label, value) for label, value in pairs if value]


def _noun(post: Post) -> str:
    return "ห้อง" if isinstance(post, Listing) else "ลูกค้า"


def _bubble(
    title: str,
    color: str,
    body: list[dict[str, Any]],
    buttons: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "type": "bubble",
        "size": "kilo",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": color,
            "paddingAll": "md",
            "contents": [_text(title, color="#FFFFFF", weight="bold", size="md")],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": body or [_text("อ่านรายละเอียดไม่ได้", size="sm", color=GREY)],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary" if i == 0 else "secondary",
                    "color": GREEN if i == 0 else None,
                    "height": "sm",
                    "action": action,
                }
                for i, action in enumerate(buttons)
            ],
        },
    }


def _clean(node: Any) -> Any:
    """Drop ``None`` values: LINE rejects a Flex message with a null field."""
    if isinstance(node, dict):
        return {k: _clean(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [_clean(v) for v in node]
    return node


def post_bubble(post: Post, title: str, note: str | None = None) -> dict[str, Any]:
    body = [_row(label, value) for label, value in facts(post)]
    gaps = missing(post)
    if gaps:
        body.append(_text("อ่านไม่เจอ: " + ", ".join(gaps), size="xs", color="#EB5757"))
    if note:
        body.append({"type": "separator", "margin": "md"})
        body.append(_text(note, size="sm", weight="bold", color=NAVY, margin="md"))
    color = GREEN if isinstance(post, Listing) else BLUE
    return _bubble(
        title,
        color,
        body,
        [
            postback("ดูโพสต์เต็ม", f"ดู {post.source}"),
            postback(f"จับคู่ {post.source}", f"จับคู่ {post.source}"),
            postback(f"ลบ {post.source}", f"ลบ {post.source}"),
        ],
    )


def match_bubble(rank: int, match: Match, show_room: bool) -> dict[str, Any]:
    other: Post = match.listing if show_room else match.request
    body = [_row(label, value) for label, value in facts(other)]
    body.append({"type": "separator", "margin": "md"})
    body += [_text("✓ " + reason, size="xs", color=GREY) for reason in match.reasons]
    return _bubble(
        f"อันดับ {rank} · {_noun(other)} {other.source} · {match.score} คะแนน",
        NAVY,
        body,
        [
            postback("ดูโพสต์เต็ม", f"ดู {other.source}"),
            postback(f"จับคู่ {other.source}", f"จับคู่ {other.source}"),
        ],
    )


def _flex(alt: str, bubbles: list[dict[str, Any]]) -> Message:
    contents: dict[str, Any] = (
        bubbles[0]
        if len(bubbles) == 1
        else {"type": "carousel", "contents": bubbles[:MAX_BUBBLES]}
    )
    alt = alt if len(alt) <= ALT_TEXT else alt[: ALT_TEXT - 1] + "…"
    return {"type": "flex", "altText": alt, "contents": _clean(contents)}


def _post_reply(reply: Reply) -> Message:
    post = reply.post
    assert post is not None
    show_room = not isinstance(post, Listing)
    if reply.kind == "saved":
        title = (
            f"บันทึก{'ห้อง' if isinstance(post, Listing) else 'ความต้องการ'} {post.source}"
        )
    else:
        title = f"{'ห้อง' if isinstance(post, Listing) else 'ความต้องการ'} {post.source}"
    if reply.matches:
        noun = "ห้องที่ตรง" if show_room else "ลูกค้าที่ตรง"
        note = f"{noun} {len(reply.matches)} ราย · เลื่อนดูทางขวา →"
    else:
        note = "ยังไม่มีห้องที่ตรง" if show_room else "ยังไม่ตรงกับลูกค้าคนไหน"
    bubbles = [post_bubble(post, title, note)]
    bubbles += [
        match_bubble(rank, m, show_room) for rank, m in enumerate(reply.matches, 1)
    ]
    return _flex(reply.text, bubbles)


def messages(reply: Reply) -> list[Message]:
    """The LINE messages for one reply (one message, with Quick Reply buttons)."""
    message: Message
    if reply.kind in ("saved", "match") and reply.post is not None:
        message = _post_reply(reply)
    elif reply.kind == "list" and reply.posts:
        message = _flex(
            reply.text,
            [post_bubble(p, f"{_noun(p)} {p.source}") for p in reply.posts],
        )
    else:
        message = {"type": "text", "text": reply.text}
    message["quickReply"] = quick_reply()
    return [message]


def welcome(store: Store) -> list[Message]:
    """First messages after an agent adds the OA: a sticker and a card with the three steps."""
    steps = [
        "1. วางโพสต์ห้องว่าง หรือโพสต์ลูกค้าหาห้อง ทั้งข้อความ",
        "2. หรือส่งรูปประกาศ/แคปหน้าจอ AI อ่านให้",
        "3. ระบบจับคู่ห้องกับลูกค้า พร้อมเหตุผลทันที",
    ]
    card: dict[str, Any] = {
        "type": "bubble",
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "md",
            "contents": [
                _text("ผู้ช่วยจับคู่ห้องเช่า", weight="bold", size="xl", color=NAVY),
                _text("สำหรับนายหน้าคอนโด ใช้ฟรี", size="sm", color=GREY),
                {"type": "separator"},
                *[_text(step, size="sm", color=NAVY) for step in steps],
                _text(
                    "เบอร์โทรและไลน์ในโพสต์ถูกซ่อนก่อนบันทึก โพสต์ของคุณมีแค่คุณที่เห็น",
                    size="xxs",
                    color=GREY,
                ),
            ],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": GREEN,
                    "action": postback("ส่งรูปโพสต์", "ส่งรูป"),
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "action": say("วิธีใช้ทั้งหมด", "วิธีใช้"),
                },
            ],
        },
    }
    alt = "สวัสดีครับ ผู้ช่วยจับคู่ห้องเช่าสำหรับนายหน้า\n\n" + help_text(store)
    message = _flex(alt, [card])
    message["quickReply"] = quick_reply()
    return [dict(STICKER), message]


def sticker_reply() -> list[Message]:
    text: Message = {
        "type": "text",
        "text": "ส่งโพสต์ห้องหรือโพสต์ลูกค้ามาได้เลย เป็นข้อความหรือรูปก็ได้",
        "quickReply": quick_reply(),
    }
    return [dict(STICKER), text]
