"""Read a file of co-agent posts and print the best rooms for each tenant request.

Posts are separated by a line holding only ``---``. Usage::

    python -m property.coagent posts.txt            # report in Thai
    python -m property.coagent posts.txt --json     # the same as JSON
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from property.coagent.match import Match, find_matches
from property.coagent.models import Listing, Request
from property.coagent.parse import parse_post

_SEPARATOR = re.compile(r"^\s*---+\s*$", re.MULTILINE)


def split_posts(text: str) -> list[str]:
    return [post.strip() for post in _SEPARATOR.split(text) if post.strip()]


def read_posts(text: str) -> tuple[list[Listing], list[Request], list[str]]:
    """Posts in file order, numbered from 1 as ``#1``, ``#2`` ...; the last list holds unread ones."""
    listings: list[Listing] = []
    requests: list[Request] = []
    unread: list[str] = []
    for number, post in enumerate(split_posts(text), start=1):
        source = f"#{number}"
        parsed = parse_post(post, source)
        if isinstance(parsed, Listing):
            listings.append(parsed)
        elif isinstance(parsed, Request):
            requests.append(parsed)
        else:
            unread.append(source)
    return listings, requests, unread


def _first_line(text: str, width: int = 70) -> str:
    line = text.splitlines()[0] if text else ""
    return line if len(line) <= width else line[: width - 1] + "…"


def render(
    listings: list[Listing],
    requests: list[Request],
    unread: list[str],
    matches: dict[str, list[Match]],
) -> str:
    lines = [f"อ่านได้ {len(listings)} ห้อง, {len(requests)} ความต้องการ"]
    if unread:
        lines.append("อ่านไม่ออกว่าเป็นห้องหรือความต้องการ: " + ", ".join(unread))
    for request in requests:
        lines.append("")
        lines.append(f"ความต้องการ {request.source}: {_first_line(request.text)}")
        found = matches.get(request.source, [])
        if not found:
            lines.append("  ยังไม่มีห้องที่ตรง")
        for rank, match in enumerate(found, start=1):
            room = match.listing
            lines.append(
                f"  {rank}. ห้อง {room.source} (คะแนน {match.score}): {_first_line(room.text)}"
            )
            lines.append("     " + "; ".join(match.reasons))
    return "\n".join(lines)


def _as_json(
    requests: list[Request], unread: list[str], matches: dict[str, list[Match]]
) -> str:
    def plain(obj: Listing | Request) -> dict[str, object]:
        data = asdict(obj)
        data["areas"] = sorted(obj.areas)
        return data

    payload = {
        "unread": unread,
        "requests": [
            {
                "request": plain(request),
                "matches": [
                    {
                        "score": m.score,
                        "reasons": list(m.reasons),
                        "listing": plain(m.listing),
                    }
                    for m in matches.get(request.source, [])
                ],
            }
            for request in requests
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="จับคู่ห้องกับความต้องการผู้เช่าจากโพสต์ co-agent"
    )
    parser.add_argument("posts", type=Path, help="ไฟล์โพสต์ คั่นแต่ละโพสต์ด้วยบรรทัด ---")
    parser.add_argument("--limit", type=int, default=5, help="จำนวนห้องสูงสุดต่อความต้องการ")
    parser.add_argument("--json", action="store_true", help="แสดงผลเป็น JSON")
    args = parser.parse_args(argv)

    listings, requests, unread = read_posts(args.posts.read_text(encoding="utf-8"))
    matches = find_matches(listings, requests, limit=args.limit)
    out = (
        _as_json(requests, unread, matches)
        if args.json
        else render(listings, requests, unread, matches)
    )
    sys.stdout.write(out + "\n")
    return 0
