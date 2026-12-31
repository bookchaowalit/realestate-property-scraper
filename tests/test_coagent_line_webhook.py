"""Offline tests for the LINE OA webhook: events, Flex cards, pictures, postbacks."""

import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from property.coagent import Listing, Request
from property.coagent import line_bot
from property.coagent.ai import OpenAIReader
from property.coagent.line_bot import LineApi, answer, create_app, valid_signature
from property.coagent.store import Store

ROOM = "ให้เช่าคอนโด Life Sukhumvit 48 ใกล้ BTS พระโขนง 1 ห้องนอน 35 ตร.ม. ค่าเช่า 15,000 บาท เลี้ยงสัตว์ได้ โทร 081-234-5678"
WANT = "ลูกค้าต้องการเช่าแถวพระโขนง 1 ห้องนอน งบ 12-15k มีแมว"
SECRET = "test-secret"


class FakeLine:
    def __init__(self, fail_reply: bool = False, fail_content: bool = False) -> None:
        self.sent: list[tuple[str, list]] = []
        self.loading_for: list[str] = []
        self.fail_reply = fail_reply
        self.fail_content = fail_content

    def reply(self, reply_token, messages):
        if self.fail_reply:
            raise httpx.ConnectError("down")
        self.sent.append((reply_token, messages))

    def content(self, message_id):
        if self.fail_content:
            raise httpx.ConnectError("down")
        return b"picture-" + message_id.encode(), "image/png"

    def loading(self, user_id):
        self.loading_for.append(user_id)


class FakeAI:
    def __init__(self, post=None, explode: bool = False) -> None:
        self.post = post
        self.explode = explode
        self.texts: list = []
        self.images: list = []

    def read_text(self, text, kind=None):
        self.texts.append((text, kind))
        return self.post

    def read_image(self, image, mime):
        if self.explode:
            raise RuntimeError("boom")
        self.images.append((image, mime))
        return self.post


@pytest.fixture
def store():
    return Store(":memory:", keep_days=60)


def _event(text=None, kind="message", source="user", **extra):
    event = {
        "type": kind,
        "replyToken": "tok",
        "source": {"type": source, "userId": "U1"},
        **extra,
    }
    if text is not None:
        event["message"] = {"type": "text", "text": text}
    return event


def ask(store, event, line=None, ai=None) -> list:
    messages = answer(store, event, line, ai)
    assert messages is not None
    return messages


def _message(kind, **fields):
    return _event(message={"type": kind, "id": "77", **fields})


def _sign(body: bytes) -> str:
    return base64.b64encode(
        hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
    ).decode()


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _check_line_limits(messages):
    """No nulls (LINE rejects them), labels within 20 characters, at most 12 bubbles."""
    assert "null" not in json.dumps(messages)
    for node in _walk(messages):
        if "label" in node:
            assert len(node["label"]) <= 20
        if node.get("type") == "carousel":
            assert len(node["contents"]) <= 12
        if node.get("type") == "flex":
            assert len(node["altText"]) <= 400


# --- events ----------------------------------------------------------------------


def test_follow_sends_sticker_and_welcome_card(store):
    messages = ask(store, _event(kind="follow"))
    assert messages[0]["type"] == "sticker"
    assert messages[1]["type"] == "flex"
    assert messages[1]["altText"].startswith("สวัสดีครับ")
    assert messages[1]["quickReply"]["items"][0]["action"]["type"] == "cameraRoll"
    _check_line_limits(messages)


def test_silent_events(store):
    assert answer(store, _event(ROOM, source="group")) is None
    assert answer(store, {"type": "message", "source": {"type": "user"}}) is None
    assert answer(store, _event(kind="unfollow")) is None
    redelivered = _event(ROOM, deliveryContext={"isRedelivery": True})
    assert answer(store, redelivered) is None
    assert store.listings("U1") == []
    assert answer(store, _event(kind="postback", postback={"data": ""})) is None


def test_sticker_and_other_messages(store):
    assert ask(store, _message("sticker"))[0]["type"] == "sticker"
    video = ask(store, _message("video"))
    assert video[0]["text"].startswith("ตอนนี้อ่านได้เฉพาะข้อความและรูป")


def test_text_post_becomes_cards_with_matches(store):
    saved = ask(store, _event(ROOM))
    assert saved[0]["type"] == "flex"
    assert saved[0]["altText"].startswith("บันทึกห้อง #1")
    assert saved[0]["contents"]["type"] == "bubble"  # nothing to match yet
    assert "quickReply" in saved[0]

    matched = ask(store, _event(WANT))
    card = matched[0]["contents"]
    assert card["type"] == "carousel" and len(card["contents"]) == 2
    header = card["contents"][1]["header"]["contents"][0]["text"]
    assert header.startswith("อันดับ 1 · ห้อง #1")
    _check_line_limits(matched)


def test_postback_runs_the_command(store):
    ask(store, _event(ROOM))
    ask(store, _event(WANT))
    data = "q=%E0%B8%88%E0%B8%B1%E0%B8%9A%E0%B8%84%E0%B8%B9%E0%B9%88+%231"  # จับคู่ #1
    reply = ask(store, _event(kind="postback", postback={"data": data}))
    assert reply[0]["altText"].startswith("ห้อง #1")
    latest = ask(store, _event(kind="postback", postback={"data": "q=จับคู่ล่าสุด"}))
    assert latest[0]["altText"].startswith("ความต้องการ #2")
    shown = ask(store, _event("ดู #1"))
    assert shown[0]["type"] == "text" and "081" not in shown[0]["text"]


def test_lists_are_carousels(store):
    empty = ask(store, _event("ห้องทั้งหมด"))
    assert empty[0]["type"] == "text"
    for _ in range(15):
        ask(store, _event(ROOM))
    rooms = ask(store, _event("ห้องทั้งหมด"))
    assert rooms[0]["type"] == "flex"
    assert len(rooms[0]["contents"]["contents"]) == 10
    _check_line_limits(rooms)


def test_loose_text_is_read_by_ai_and_merged(store):
    line = FakeLine()
    ai = FakeAI(
        Listing(source="#new", text="x", price_thb=12_000, areas=frozenset({"on nut"}))
    )
    text = "มีห้องว่างค่ะ ห้องสวยมาก ติดต่อได้เลยนะคะ"
    reply = ask(store, _event(text), line, ai)
    assert ai.texts and line.loading_for == ["U1"]
    room = store.listings("U1")[0]
    assert room.price_thb == 12_000 and room.areas == {"on nut"}
    assert reply[0]["altText"].startswith("บันทึกห้อง #1")


def test_well_read_text_does_not_call_ai(store):
    ai = FakeAI()
    ask(store, _event(ROOM), FakeLine(), ai)
    assert ai.texts == []


def test_picture_is_read_by_ai(store):
    line = FakeLine()
    want = Request(
        source="#new",
        text="หาห้อง 1 ห้องนอน งบ 18,000-22,000",
        budget_max_thb=15_000,
        areas=frozenset({"phra khanong"}),
    )
    reply = ask(store, _message("image"), line, FakeAI(want))
    saved = store.requests("U1")[0]
    assert (saved.budget_min_thb, saved.budget_max_thb, saved.bedrooms) == (
        18_000,
        22_000,
        1,
    )
    assert saved.areas == {"phra khanong"}  # filled in by the AI
    assert reply[0]["altText"].startswith("บันทึกความต้องการ #1")
    assert line.loading_for == ["U1"]


def test_picture_failures(store):
    assert "อ่านรูปไม่ได้" in ask(store, _message("image"))[0]["text"]
    external = _message("image", contentProvider={"type": "external"})
    assert "จากลิงก์" in ask(store, external, FakeLine(), FakeAI())[0]["text"]
    broken = ask(store, _message("image"), FakeLine(fail_content=True), FakeAI())
    assert "โหลดรูปไม่สำเร็จ" in broken[0]["text"]
    unread = ask(store, _message("image"), FakeLine(), FakeAI(None))
    assert unread[0]["text"].startswith("อ่านไม่ออกว่ารูปนี้")


# --- webhook ---------------------------------------------------------------------


def test_signature():
    assert valid_signature(SECRET, b"{}", _sign(b"{}"))
    assert not valid_signature(SECRET, b"{}", "wrong")
    assert not valid_signature("", b"{}", _sign(b"{}"))
    assert not valid_signature(SECRET, b"{}", None)


def test_readyz_says_when_the_posts_cannot_be_read(store):
    client = TestClient(create_app(store, SECRET, FakeLine(), FakeAI()))
    ready = client.get("/readyz")
    assert (ready.status_code, ready.json()) == (200, {"status": "ready"})
    store._db.close()
    gone = client.get("/readyz")
    assert (gone.status_code, gone.json()) == (503, {"status": "not_ready"})
    assert client.get("/health").status_code == 200


def test_webhook_replies_after_answering(store):
    line = FakeLine()
    client = TestClient(create_app(store, SECRET, line, FakeAI()))
    assert client.get("/health").json() == {"status": "ok"}
    body = json.dumps({"events": [_event(ROOM), _event(ROOM, source="group")]}).encode()
    bad = client.post("/webhook", content=body, headers={"x-line-signature": "bad"})
    assert bad.status_code == 401 and line.sent == []

    ok = client.post(
        "/webhook", content=body, headers={"x-line-signature": _sign(body)}
    )
    assert ok.status_code == 200
    assert len(line.sent) == 1 and line.sent[0][0] == "tok"
    assert line.sent[0][1][0]["altText"].startswith("บันทึกห้อง #1")


def test_webhook_survives_errors(store):
    client = TestClient(
        create_app(store, SECRET, FakeLine(fail_reply=True), FakeAI(explode=True))
    )
    body = json.dumps({"events": [_message("image"), _event(ROOM)]}).encode()
    response = client.post(
        "/webhook", content=body, headers={"x-line-signature": _sign(body)}
    )
    assert response.status_code == 200
    assert len(store.listings("U1")) == 1  # the bad picture did not stop the next event


def test_create_app_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    monkeypatch.setenv("COAGENT_DB", str(tmp_path / "c.db"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = TestClient(create_app())
    body = json.dumps({"events": []}).encode()
    response = client.post(
        "/webhook", content=body, headers={"x-line-signature": _sign(body)}
    )
    assert response.status_code == 200


def test_ai_from_environment(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert line_bot._ai_from_environment() is None
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("COAGENT_AI_MODEL", "model-x")
    monkeypatch.setenv("COAGENT_AI_DAILY_LIMIT", "7")
    reader = line_bot._ai_from_environment()
    assert isinstance(reader, OpenAIReader)
    assert reader.model == "model-x" and reader.daily_limit == 7


def test_line_api_calls(monkeypatch):
    calls = []

    def fake_post(url, headers, json, timeout):
        calls.append((url, headers, json))
        if url.endswith("/loading/start"):
            raise httpx.ConnectError("down")
        return httpx.Response(200, request=httpx.Request("POST", url))

    def fake_get(url, headers, timeout):
        calls.append((url, headers, None))
        return httpx.Response(
            200,
            content=b"img",
            headers={"content-type": "image/png"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "get", fake_get)
    api = LineApi("token-x")
    api.reply("tok", [{"type": "text", "text": "hi"}] * 7)
    api.loading("U1")  # a failure is ignored
    assert api.content("55") == (b"img", "image/png")

    url, headers, payload = calls[0]
    assert (
        url.endswith("/message/reply") and headers["Authorization"] == "Bearer token-x"
    )
    assert payload["replyToken"] == "tok" and len(payload["messages"]) == 5
    assert calls[1][2] == {"chatId": "U1", "loadingSeconds": 20}
    assert calls[2][0] == "https://api-data.line.me/v2/bot/message/55/content"
