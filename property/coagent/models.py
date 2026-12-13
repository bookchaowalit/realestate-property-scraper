"""Data shapes for co-agent posts: a room on offer and a tenant's request."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class PostKind(str, Enum):
    """What a post is about."""

    LISTING = "listing"
    REQUEST = "request"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Listing:
    """A room an agent or owner offers for rent. ``None`` means the post did not say."""

    source: str
    text: str
    price_thb: int | None = None
    size_sqm: float | None = None
    bedrooms: int | None = None
    floor: int | None = None
    project: str | None = None
    areas: frozenset[str] = frozenset()
    pets: bool | None = None


@dataclass(frozen=True)
class Request:
    """What a tenant wants. ``pets=True`` means the tenant has a pet."""

    source: str
    text: str
    budget_min_thb: int | None = None
    budget_max_thb: int | None = None
    bedrooms: int | None = None
    size_min_sqm: float | None = None
    project: str | None = None
    areas: frozenset[str] = frozenset()
    pets: bool | None = None
