"""The bot's rich menu: the banner of six buttons under the chat.

    python -m property.coagent.richmenu draw richmenu.png \\
        --font NotoSansThai-Bold.ttf --body-font NotoSansThai-Regular.ttf --emoji NotoColorEmoji.ttf
    LINE_CHANNEL_ACCESS_TOKEN=... python -m property.coagent.richmenu install richmenu.png

``install`` checks the menu with LINE, creates it, uploads the picture, makes it
every user's default and then deletes the menus it replaced. Drawing needs
Pillow (dev extra) and fonts with Thai; it is a local step, not part of the bot.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

API = "https://api.line.me/v2/bot"
DATA_API = "https://api-data.line.me/v2/bot"
WIDTH, HEIGHT = 2500, 1686
COLUMNS, ROWS = 3, 2
DEFAULT_OA = "@926flsbk"
MAX_IMAGE_BYTES = 1_000_000  # LINE's limit for a rich menu picture


@dataclass(frozen=True)
class Button:
    emoji: str
    title: str
    subtitle: str
    color: str
    action: dict[str, Any]


def buttons(oa_id: str = DEFAULT_OA) -> list[Button]:
    from property.coagent.line_ui import postback, say

    return [
        Button("🏢", "ห้องทั้งหมด", "ห้องที่บันทึกไว้", "#06C755", say("ห้องทั้งหมด", "ห้องทั้งหมด")),
        Button(
            "🙋",
            "ลูกค้าทั้งหมด",
            "ความต้องการลูกค้า",
            "#2F80ED",
            say("ลูกค้าทั้งหมด", "ลูกค้าทั้งหมด"),
        ),
        Button(
            "🔗", "จับคู่ล่าสุด", "เทียบโพสต์ล่าสุด", "#F2994A", postback("จับคู่ล่าสุด", "จับคู่ล่าสุด")
        ),
        Button(
            "📷",
            "ส่งรูปโพสต์",
            "ระบบอ่านรูปประกาศให้",
            "#EB5757",
            postback("ส่งรูปโพสต์", "ส่งรูป"),
        ),
        Button("💡", "วิธีใช้", "คำสั่งทั้งหมด", "#9B51E0", say("วิธีใช้", "วิธีใช้")),
        Button(
            "📣",
            "ชวนเพื่อน",
            "แชร์บอทให้นายหน้า",
            "#00A3BF",
            {
                "type": "uri",
                "label": "ชวนเพื่อน",
                "uri": f"https://line.me/R/nv/recommendOA/{oa_id}",
            },
        ),
    ]


def _cells() -> list[tuple[int, int, int, int]]:
    """(x, y, width, height) of each button, left to right, top to bottom; no gaps."""
    xs = [WIDTH * c // COLUMNS for c in range(COLUMNS + 1)]
    ys = [HEIGHT * r // ROWS for r in range(ROWS + 1)]
    return [
        (xs[c], ys[r], xs[c + 1] - xs[c], ys[r + 1] - ys[r])
        for r in range(ROWS)
        for c in range(COLUMNS)
    ]


def definition(oa_id: str = DEFAULT_OA) -> dict[str, Any]:
    return {
        "size": {"width": WIDTH, "height": HEIGHT},
        "selected": True,
        "name": "coagent-main",
        "chatBarText": "เมนูจับคู่ห้อง",
        "areas": [
            {
                "bounds": {"x": x, "y": y, "width": w, "height": h},
                "action": button.action,
            }
            for (x, y, w, h), button in zip(_cells(), buttons(oa_id))
        ],
    }


def draw(
    path: Path,
    font: str | None = None,
    body_font: str | None = None,
    emoji_font: str | None = None,
) -> None:
    """Draw the banner. Without fonts it uses Pillow's default (for tests only: no Thai)."""
    from PIL import Image, ImageDraw, ImageFont

    def load(name: str | None, size: int) -> Any:
        return ImageFont.truetype(name, size) if name else ImageFont.load_default(size)

    title_font, sub_font = load(font, 104), load(body_font or font, 62)
    image = Image.new("RGB", (WIDTH, HEIGHT), "#0F1B2D")
    pen = ImageDraw.Draw(image)
    for (x, y, w, h), button in zip(_cells(), buttons()):
        pad = 22
        pen.rounded_rectangle(
            (x + pad, y + pad, x + w - pad, y + h - pad), radius=56, fill="#18283F"
        )
        cx = x + w // 2
        cy = y + 300
        pen.ellipse((cx - 165, cy - 165, cx + 165, cy + 165), fill=button.color)
        if emoji_font:
            # Colour emoji fonts come in one bitmap size (109): draw, then scale up.
            glyph = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
            ImageDraw.Draw(glyph).text(
                (80, 80),
                button.emoji,
                font=ImageFont.truetype(emoji_font, 109),
                anchor="mm",
                embedded_color=True,
            )
            glyph = glyph.resize((200, 200), Image.Resampling.LANCZOS)
            image.paste(glyph, (cx - 100, cy - 100), glyph)
        pen.text(
            (cx, y + 590), button.title, font=title_font, fill="#FFFFFF", anchor="mm"
        )
        pen.text(
            (cx, y + 715), button.subtitle, font=sub_font, fill="#B8C4D6", anchor="mm"
        )
    image.save(path, optimize=True)


def install(token: str, image: bytes, oa_id: str = DEFAULT_OA) -> str:
    """Make this menu every user's default and delete the old ones; returns its ID."""
    if len(image) > MAX_IMAGE_BYTES:
        raise ValueError("rich menu picture is over 1 MB")
    auth = {"Authorization": f"Bearer {token}"}
    body = definition(oa_id)
    httpx.post(
        f"{API}/richmenu/validate", headers=auth, json=body, timeout=20
    ).raise_for_status()
    created = httpx.post(f"{API}/richmenu", headers=auth, json=body, timeout=20)
    created.raise_for_status()
    menu_id = str(created.json()["richMenuId"])
    mime = "image/png" if image[:4] == b"\x89PNG" else "image/jpeg"
    httpx.post(
        f"{DATA_API}/richmenu/{menu_id}/content",
        headers={**auth, "Content-Type": mime},
        content=image,
        timeout=60,
    ).raise_for_status()
    httpx.post(
        f"{API}/user/all/richmenu/{menu_id}", headers=auth, timeout=20
    ).raise_for_status()
    listed = httpx.get(f"{API}/richmenu/list", headers=auth, timeout=20)
    listed.raise_for_status()
    for old in listed.json().get("richmenus", []):
        if old.get("richMenuId") != menu_id:
            httpx.delete(
                f"{API}/richmenu/{old['richMenuId']}", headers=auth, timeout=20
            ).raise_for_status()
    return menu_id


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m property.coagent.richmenu")
    commands = parser.add_subparsers(dest="command", required=True)
    drawing = commands.add_parser("draw", help="draw the banner picture")
    drawing.add_argument("out", type=Path)
    drawing.add_argument("--font", help="bold font with Thai, for the titles")
    drawing.add_argument("--body-font", help="font with Thai, for the small lines")
    drawing.add_argument("--emoji", help="colour emoji font (NotoColorEmoji.ttf)")
    installing = commands.add_parser("install", help="make it the default menu")
    installing.add_argument("image", type=Path)
    installing.add_argument("--oa", default=os.environ.get("COAGENT_OA_ID", DEFAULT_OA))
    args = parser.parse_args(argv)

    if args.command == "draw":
        draw(args.out, args.font, args.body_font, args.emoji)
        print(f"drew {args.out} ({args.out.stat().st_size:,} bytes)")
        return 0
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
    if not token:
        print("LINE_CHANNEL_ACCESS_TOKEN is not set", file=sys.stderr)
        return 2
    print("rich menu", install(token, args.image.read_bytes(), args.oa))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
