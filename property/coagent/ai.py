"""Read a post with an AI model when the rules cannot: loose wording, or a picture of a post.

Uses OpenAI's Responses API with a strict JSON schema, so the answer always has
the same shape. Text is redacted before it leaves (no phone numbers or LINE IDs);
a picture cannot be, so its transcription is redacted on the way back. OpenAI is
asked not to store the request (``store: false``). A daily cap bounds the cost.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from property.coagent.models import Listing, PostKind, Request
from property.coagent.parse import AREA_NAMES, redact

log = logging.getLogger(__name__)

URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-5.4-mini"
MAX_TEXT = 6_000
MAX_IMAGE_BYTES = 10_000_000

Post = Listing | Request

PROMPT = """You read one rental post from a Bangkok condo co-agent group (Thai or English).
Decide what it is:
- "listing": a room offered for rent (ห้องว่าง, ให้เช่า, ปล่อยเช่า).
- "request": a tenant or agent looking for a room (หาห้อง, ลูกค้าต้องการ, งบ).
- "other": anything else, including rooms offered only for sale.
Fill only what the post states and use null when it does not say. Never guess.
- price_thb: monthly rent in baht for a listing ("15k" = 15000, "1.5หมื่น" = 15000).
- budget_min_thb, budget_max_thb: the tenant's monthly budget; one figure is the maximum.
- bedrooms: 0 for a studio.
- size_sqm: the room's size; for a request, the smallest size wanted.
- floor: the floor of the room.
- pets: for a listing, true if pets are allowed and false if not; for a request, true if the tenant has a pet.
- areas: the areas and train stations the post names, from the allowed names only
  (for example BTS อ่อนนุช is "on nut"); an empty list if none.
- project: the condo's name as written, without words like คอนโด or โครงการ.
- text: the post's full text as written; for a picture, type out every line it shows.
Read every figure, including those in a picture: rent or budget, bedrooms, size and floor."""


def _nullable(kind: str) -> dict[str, Any]:
    return {"type": [kind, "null"]}


SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "kind": {"type": "string", "enum": ["listing", "request", "other"]},
        "text": {"type": "string"},
        "project": _nullable("string"),
        "areas": {
            "type": "array",
            "items": {"type": "string", "enum": list(AREA_NAMES)},
        },
        "price_thb": _nullable("integer"),
        "budget_min_thb": _nullable("integer"),
        "budget_max_thb": _nullable("integer"),
        "bedrooms": _nullable("integer"),
        "size_sqm": _nullable("number"),
        "floor": _nullable("integer"),
        "pets": _nullable("boolean"),
    },
    "required": [
        "kind",
        "text",
        "project",
        "areas",
        "price_thb",
        "budget_min_thb",
        "budget_max_thb",
        "bedrooms",
        "size_sqm",
        "floor",
        "pets",
    ],
}


class PostReader(Protocol):
    """Anything that can read a post from text or from a picture."""

    def read_text(self, text: str, kind: PostKind | None = None) -> Post | None: ...

    def read_image(self, image: bytes, mime: str) -> Post | None: ...


def _number(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def _int(data: dict[str, Any], key: str, positive: bool = True) -> int | None:
    value = _number(data, key)
    if value is None or (positive and value == 0):
        return None
    return int(value)


def to_post(
    data: dict[str, Any], kind: PostKind | None, fallback: str = ""
) -> Post | None:
    """Build a post from the model's answer; a forced ``kind`` wins over the model's."""
    found = {"listing": PostKind.LISTING, "request": PostKind.REQUEST}.get(
        str(data.get("kind"))
    )
    kind = kind or found
    if kind is None:
        return None
    text = redact(str(data.get("text") or fallback).strip())[:MAX_TEXT]
    areas = frozenset(a for a in data.get("areas") or [] if a in AREA_NAMES)
    project = str(data["project"]).strip() or None if data.get("project") else None
    pets = data.get("pets") if isinstance(data.get("pets"), bool) else None
    bedrooms = _int(data, "bedrooms", positive=False)
    size = _number(data, "size_sqm") or None
    if kind is PostKind.LISTING:
        return Listing(
            source="#new",
            text=text,
            price_thb=_int(data, "price_thb"),
            size_sqm=size,
            bedrooms=bedrooms,
            floor=_int(data, "floor"),
            project=project,
            areas=areas,
            pets=pets,
        )
    low, high = _int(data, "budget_min_thb"), _int(data, "budget_max_thb")
    if low and not high:
        low, high = None, low  # one figure is the most the tenant will pay
    if low and high and low > high:
        low, high = high, low
    return Request(
        source="#new",
        text=text,
        budget_min_thb=low,
        budget_max_thb=high,
        bedrooms=bedrooms,
        size_min_sqm=size,
        project=project,
        areas=areas,
        pets=pets,
    )


def _output_json(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The JSON the model wrote, from a Responses API result."""
    for item in payload.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") == "output_text":
                data = json.loads(part.get("text") or "")
                return data if isinstance(data, dict) else None
    return None


class OpenAIReader:
    """Reads posts with an OpenAI model, at most ``daily_limit`` calls a day."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        daily_limit: int = 300,
        post: Callable[..., httpx.Response] = httpx.post,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = api_key
        self.model = model
        self.daily_limit = daily_limit
        self._post = post
        self._clock = clock
        self._lock = threading.Lock()
        self._day = -1
        self._used = 0

    def _allow(self) -> bool:
        day = int(self._clock() // 86_400)
        with self._lock:
            if day != self._day:
                self._day, self._used = day, 0
            if self._used >= self.daily_limit:
                return False
            self._used += 1
            return True

    def _ask(self, content: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not self._key or not self._allow():
            return None
        body = {
            "model": self.model,
            "input": [
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": content},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "rental_post",
                    "strict": True,
                    "schema": SCHEMA,
                }
            },
            "reasoning": {"effort": "low"},
            "store": False,
        }
        try:
            response = self._post(
                URL,
                headers={"Authorization": f"Bearer {self._key}"},
                json=body,
                timeout=45,
            )
            response.raise_for_status()
            return _output_json(response.json())
        except (httpx.HTTPError, ValueError) as error:
            # Never log the post or the answer: both hold an agent's post.
            log.warning("AI read failed: %s", type(error).__name__)
            return None

    def read_text(self, text: str, kind: PostKind | None = None) -> Post | None:
        shown = redact(text.strip())[:MAX_TEXT]
        data = self._ask([{"type": "input_text", "text": shown}])
        return to_post(data, kind, shown) if data else None

    def read_image(self, image: bytes, mime: str) -> Post | None:
        if not image or len(image) > MAX_IMAGE_BYTES:
            return None
        encoded = base64.b64encode(image).decode()
        data = self._ask(
            [
                {"type": "input_text", "text": "Read the rental post in this picture."},
                {"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"},
            ]
        )
        return to_post(data, None) if data else None
