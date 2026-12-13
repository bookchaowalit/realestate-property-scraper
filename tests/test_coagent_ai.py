"""Offline tests for the AI post reader (OpenAI is faked)."""

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from property.coagent import Listing, PostKind, Request
from property.coagent.ai import SCHEMA, URL, OpenAIReader, to_post
from property.coagent.bot import handle_text, merge
from property.coagent.store import Store

ANSWER = {
    "kind": "listing",
    "text": "ห้องว่าง อ่อนนุช 12,000 โทร 081-234-5678",
    "project": "Ideo",
    "areas": ["on nut", "mars"],
    "price_thb": 12_000,
    "budget_min_thb": None,
    "budget_max_thb": None,
    "bedrooms": 0,
    "size_sqm": 28.5,
    "floor": 7,
    "pets": False,
}


class FakeOpenAI:
    def __init__(self, answer=None, status=200, raw=None):
        self.answer = ANSWER if answer is None else answer
        self.status = status
        self.raw = raw
        self.bodies: list = []

    def __call__(self, url, headers, json, timeout):
        assert url == URL and headers["Authorization"] == "Bearer sk-test"
        self.bodies.append(json)
        text = self.raw if self.raw is not None else _dumps(self.answer)
        payload = {
            "output": [
                {"type": "reasoning", "content": []},
                {"type": "message", "content": [{"type": "output_text", "text": text}]},
            ]
        }
        return httpx.Response(
            self.status, json=payload, request=httpx.Request("POST", url)
        )


def _dumps(data):
    return json.dumps(data, ensure_ascii=False)


def test_schema_is_strict_and_complete():
    assert SCHEMA["additionalProperties"] is False
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"])
    assert "on nut" in SCHEMA["properties"]["areas"]["items"]["enum"]


def test_read_text_sends_redacted_text_and_builds_a_room():
    fake = FakeOpenAI()
    reader = OpenAIReader("sk-test", post=fake)
    room = reader.read_text("ห้องว่าง อ่อนนุช โทร 081-234-5678")
    body = fake.bodies[0]
    assert body["store"] is False
    assert body["text"]["format"]["strict"] is True
    assert "081" not in _dumps(body)
    assert isinstance(room, Listing)
    assert room.price_thb == 12_000 and room.bedrooms == 0 and room.floor == 7
    assert room.areas == {"on nut"}  # names outside the list are dropped
    assert room.project == "Ideo" and room.pets is False
    assert "081" not in room.text


def test_read_image_sends_a_data_url():
    fake = FakeOpenAI({**ANSWER, "kind": "request", "budget_min_thb": 15_000})
    want = OpenAIReader("sk-test", post=fake).read_image(b"\x89PNG", "image/png")
    image = fake.bodies[0]["input"][1]["content"][1]
    assert image["image_url"].startswith("data:image/png;base64,")
    assert isinstance(want, Request)
    assert (
        want.budget_min_thb is None and want.budget_max_thb == 15_000
    )  # one figure is the max
    assert want.size_min_sqm == 28.5


def test_failures_return_none():
    assert OpenAIReader("", post=FakeOpenAI()).read_text("x") is None
    assert OpenAIReader("sk-test", post=FakeOpenAI(status=500)).read_text("x") is None
    assert (
        OpenAIReader("sk-test", post=FakeOpenAI(raw="not json")).read_text("x") is None
    )
    assert OpenAIReader("sk-test", post=FakeOpenAI(raw="[1]")).read_text("x") is None
    assert (
        OpenAIReader("sk-test", post=FakeOpenAI({**ANSWER, "kind": "other"})).read_text(
            "x"
        )
        is None
    )
    reader = OpenAIReader("sk-test", post=FakeOpenAI())
    assert reader.read_image(b"", "image/png") is None
    assert reader.read_image(b"x" * 10_000_001, "image/png") is None


def test_daily_limit_resets_next_day():
    now = [0.0]
    fake = FakeOpenAI()
    reader = OpenAIReader("sk-test", daily_limit=1, post=fake, clock=lambda: now[0])
    assert reader.read_text("a") is not None
    assert reader.read_text("b") is None
    now[0] = 86_400.0
    assert reader.read_text("c") is not None
    assert len(fake.bodies) == 2


def test_to_post_cleans_numbers():
    data = {
        **ANSWER,
        "kind": "request",
        "budget_min_thb": 20_000,
        "budget_max_thb": 10_000,
    }
    want = to_post(data, None)
    assert isinstance(want, Request)
    assert (want.budget_min_thb, want.budget_max_thb) == (10_000, 20_000)
    odd = to_post(
        {"kind": "listing", "price_thb": True, "floor": -2, "project": "  "}, None
    )
    assert isinstance(odd, Listing)
    assert odd.price_thb is None and odd.floor is None and odd.project is None
    forced = to_post({"kind": "other"}, PostKind.REQUEST, "หาห้อง")
    assert isinstance(forced, Request) and forced.text == "หาห้อง"


def test_merge_keeps_rules_and_fills_gaps():
    rules = Listing(source="#new", text="rules", price_thb=9_000)
    ai = Listing(
        source="#new", text="ai", price_thb=1, areas=frozenset({"ari"}), pets=True
    )
    merged = merge(rules, ai)
    assert merged == Listing(
        source="#new",
        text="rules",
        price_thb=9_000,
        areas=frozenset({"ari"}),
        pets=True,
    )
    assert merge(None, ai) is ai and merge(rules, None) is rules
    assert merge(rules, Request(source="#new", text="x")) is rules


def test_bot_uses_reader_only_for_long_unread_text():
    store = Store(":memory:")
    calls = []

    def reader(text, kind):
        calls.append((text, kind))
        return None

    assert handle_text(store, "a", "สวัสดี", reader).startswith("ส่งโพสต์ห้องเช่า")
    assert calls == []
    handle_text(store, "a", "ห้อง: ห้องสวยมาก ติดต่อ 081-234-5678", reader)
    assert len(calls) == 1
    assert "081" not in calls[0][0] and calls[0][1] is PostKind.LISTING
