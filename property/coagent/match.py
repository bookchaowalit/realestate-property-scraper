"""Rank rooms for each tenant request, with reasons an agent can read (Thai).

A room is left out when a fact shows it cannot work: over budget, too few
bedrooms, too small, no pets while the tenant has one, or a different place.
A fact the post did not give is not held against the room; the reasons say
what to ask the other agent instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from property.coagent.models import Listing, Request
from property.coagent.parse import same_project

# A room up to 5% over budget is still shown: rent is often negotiable.
PRICE_TOLERANCE = 0.05
SIZE_TOLERANCE = 0.05

POINTS_PROJECT = 30
POINTS_AREA = 25
POINTS_PRICE = 30
POINTS_BEDROOMS = 20
POINTS_PETS = 15
POINTS_SIZE = 10


@dataclass(frozen=True)
class Match:
    listing: Listing
    request: Request
    score: int
    reasons: tuple[str, ...]


def _place(listing: Listing, request: Request) -> tuple[int, str] | None:
    """Points for location; ``None`` when the request names a place the room is not in."""
    if (
        request.project
        and listing.project
        and same_project(request.project, listing.project)
    ):
        return POINTS_PROJECT, f"โครงการตรงกัน: {listing.project}"
    shared = request.areas & listing.areas
    if shared:
        return POINTS_AREA, "ย่านตรงกัน: " + ", ".join(sorted(shared))
    if request.project or request.areas:
        return None
    return 0, ""


def match_one(listing: Listing, request: Request) -> Match | None:
    """Score one room for one request; ``None`` when it cannot fit or nothing could be compared."""
    score = 0
    reasons: list[str] = []

    place = _place(listing, request)
    if place is None:
        return None
    score += place[0]
    if place[1]:
        reasons.append(place[1])

    if request.budget_max_thb is not None:
        if listing.price_thb is None:
            reasons.append("ไม่ระบุราคา ต้องถาม")
        elif listing.price_thb > request.budget_max_thb * (1 + PRICE_TOLERANCE):
            return None
        else:
            score += POINTS_PRICE
            over = listing.price_thb > request.budget_max_thb
            reasons.append(
                f"ราคา {listing.price_thb:,} บาท "
                + ("เกินงบเล็กน้อย ลองต่อรอง" if over else "อยู่ในงบ")
            )

    if request.bedrooms is not None:
        if listing.bedrooms is None:
            reasons.append("ไม่ระบุจำนวนห้องนอน ต้องถาม")
        elif listing.bedrooms < request.bedrooms:
            return None
        else:
            score += POINTS_BEDROOMS
            reasons.append("ห้องนอนพอ" if listing.bedrooms else "สตูดิโอตรงตามที่ต้องการ")

    if request.size_min_sqm is not None and listing.size_sqm is not None:
        if listing.size_sqm < request.size_min_sqm * (1 - SIZE_TOLERANCE):
            return None
        score += POINTS_SIZE
        reasons.append(f"ขนาด {listing.size_sqm:g} ตร.ม.")

    if request.pets:
        if listing.pets is False:
            return None
        if listing.pets:
            score += POINTS_PETS
            reasons.append("เลี้ยงสัตว์ได้")
        else:
            reasons.append("ไม่ระบุเรื่องสัตว์เลี้ยง ต้องถาม")

    if score == 0:
        return None
    return Match(listing=listing, request=request, score=score, reasons=tuple(reasons))


def find_matches(
    listings: Iterable[Listing], requests: Iterable[Request], limit: int = 5
) -> dict[str, list[Match]]:
    """Best rooms per request (by ``Request.source``), highest score first, cheaper first on a tie."""
    rooms = list(listings)
    result: dict[str, list[Match]] = {}
    for request in requests:
        found = [
            m for m in (match_one(room, request) for room in rooms) if m is not None
        ]
        found.sort(key=lambda m: (-m.score, m.listing.price_thb or 0, m.listing.source))
        result[request.source] = found[:limit]
    return result
