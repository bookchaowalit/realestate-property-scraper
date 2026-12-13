"""Offline tests for the co-agent LINE OA: store, replies and webhook."""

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
from property.coagent.bot import describe, handle_text
from property.coagent.line_bot import answer, create_app, line_reply, valid_signature
from property.coagent.store import Store

ROOM = "ให้เช่าคอนโด Life Sukhumvit 48 ใกล้ BTS พระโขนง 1 ห้องนอน 35 ตร.ม. ค่าเช่า 15,000 บาท เลี้ยงสัตว์ได้ โทร 081-234-5678"
WANT = "ลูกค้าต้องการเช่าแถวพระโขนง 1 ห้องนอน งบ 12-15k มีแมว"
SECRET = "test-secret"


@pytest.fixture
def store():
    return Store(":memory:", keep_days=60)


# --- store -----------------------------------------------------------------------


def test_store_round_trip_and_owner_isolation(store):
    room = store.add(
        "agent-a",
        Listing(source="x", text="r", price_thb=9_000, areas=frozenset({"on nut"})),
    )
    assert room.source == "#1"
    store.add("agent-b", Request(source="x", text="w", budget_max_thb=10_000))
    assert store.listings("agent-a") == [room]
    assert store.listings("agent-b") == []
    assert store.requests("agent-a") == []
    assert store.get("agent-a", 1) == room
    assert store.get("agent-b", 1) is None  # another agent's post is not visible
    assert not store.delete("agent-b", 1)
    assert store.delete("agent-a", 1)
    assert store.listings("agent-a") == []
    assert store.forget("agent-b") == 1


def test_store_drops_old_posts(store):
    store.add("a", Listing(source="x", text="old"), now=0)
    store.add("a", Listing(source="x", text="new"), now=61 * 86_400)
    assert [room.text for room in store.listings("a")] == ["new"]


# --- replies ---------------------------------------------------------------------


def test_room_then_request_is_matched_and_contact_hidden(store):
    saved = handle_text(store, "a", ROOM)
    assert saved.startswith("บันทึกห้อง #1: Life Sukhumvit 48 · 15,000 บาท · 1 ห้องนอน")
    assert "ตรงกับลูกค้า 0 ราย" in saved
    assert "081" not in store.listings("a")[0].text

    reply = handle_text(store, "a", WANT)
    assert reply.startswith("บันทึกความต้องการ #2: งบ 12,000-15,000 บาท · 1 ห้องนอน")
    assert "ห้องที่ตรง 1 ห้อง:" in reply
    assert "1. #1 (คะแนน 90)" in reply
    assert "แยกผิด? พิมพ์ ลบ #2 แล้วส่งใหม่โดยขึ้นต้นว่า ห้อง:" in reply


def test_request_first_then_room_names_the_client(store):
    handle_text(store, "a", WANT)
    reply = handle_text(store, "a", ROOM)
    assert "ตรงกับลูกค้า 1 ราย:" in reply
    assert "1. #1 (คะแนน 90) งบ 12,000-15,000 บาท" in reply


def test_another_agents_posts_never_match(store):
    handle_text(store, "a", ROOM)
    reply = handle_text(store, "b", WANT)
    assert "ยังไม่มีห้องที่ตรง" in reply


def test_commands(store):
    assert "คำสั่ง:" in handle_text(store, "a", "วิธีใช้")
    assert "60 วัน" in handle_text(store, "a", "help")
    assert handle_text(store, "a", "ห้องทั้งหมด").startswith("ยังไม่มีห้องที่บันทึกไว้ วางโพสต์ห้อง")
    handle_text(store, "a", ROOM)
    handle_text(store, "a", WANT)
    assert handle_text(store, "a", "ห้องทั้งหมด").startswith("ห้องที่บันทึกไว้ 1 รายการ")
    assert "#2 งบ" in handle_text(store, "a", "ลูกค้าทั้งหมด")
    assert "1. #2" in handle_text(store, "a", "จับคู่ #1")
    assert "1. #1" in handle_text(store, "a", "match 2")
    assert handle_text(store, "a", "จับคู่ #9") == "ไม่พบ #9"
    assert handle_text(store, "a", "ลบ #9") == "ไม่พบ #9"
    assert handle_text(store, "a", "ลบ #1") == "ลบ #1 แล้ว"
    assert "ยังไม่มีห้องที่ตรง" in handle_text(store, "a", "จับคู่ #2")
    assert handle_text(store, "a", "ลบทั้งหมด  ยืนยัน") == "ลบโพสต์ของคุณแล้ว 1 รายการ"


def test_room_with_no_client_yet_via_match_command(store):
    handle_text(store, "a", ROOM)
    assert "ยังไม่ตรงกับลูกค้าคนไหน" in handle_text(store, "a", "จับคู่ #1")


def test_forced_kind_and_unreadable(store):
    assert handle_text(store, "a", ".").startswith("ส่งโพสต์ห้องเช่า")
    assert "คำสั่ง:" in handle_text(store, "a", "สวัสดีครับ")
    long_chat = "วันนี้อากาศดีมากเลยนะครับ ไปเที่ยวไหนกันดี"
    assert handle_text(store, "a", long_chat).startswith("อ่านไม่ออก")
    reply = handle_text(store, "a", "ลูกค้า: อ่อนนุช 10,000")
    assert reply.startswith("บันทึกความต้องการ #1: งบไม่เกิน 10,000 บาท · on nut")
    reply = handle_text(store, "a", "ห้อง: สวยมาก")
    assert reply.startswith("บันทึกห้อง #2: อ่านรายละเอียดไม่ได้")
    assert "อ่านไม่เจอ: ราคา, ย่านหรือโครงการ" in reply


def test_describe_studio_and_pets():
    room = Listing(source="#1", text="", bedrooms=0, size_sqm=28.5, floor=8, pets=False)
    assert describe(room) == "สตูดิโอ · 28.5 ตร.ม. · ชั้น 8 · ห้ามเลี้ยงสัตว์"
    want = Request(source="#2", text="", size_min_sqm=30, project="Ideo", pets=True)
    assert describe(want) == "อย่างน้อย 30 ตร.ม. · Ideo · มีสัตว์เลี้ยง"


def test_long_reply_is_cut_to_line_limit(store):
    for _ in range(40):
        store.add(
            "a",
            Listing(source="x", text="r " * 200, price_thb=10_000, project="X " * 60),
        )
    assert len(handle_text(store, "a", "ห้องทั้งหมด")) <= 4_900


# --- webhook ---------------------------------------------------------------------


def _sign(body: bytes) -> str:
    return base64.b64encode(
        hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
    ).decode()


def _event(
    text: str | None = None, kind: str = "message", source: str = "user", **extra
):
    event = {
        "type": kind,
        "replyToken": "tok",
        "source": {"type": source, "userId": "U1"},
        **extra,
    }
    if text is not None:
        event["message"] = {"type": "text", "text": text}
    return event


def test_signature():
    assert valid_signature(SECRET, b"{}", _sign(b"{}"))
    assert not valid_signature(SECRET, b"{}", "wrong")
    assert not valid_signature("", b"{}", _sign(b"{}"))
    assert not valid_signature(SECRET, b"{}", None)


def test_answer_event_kinds(store):
    assert "สวัสดีครับ" in (answer(store, _event(kind="follow")) or "")
    assert answer(store, _event(ROOM, source="group")) is None
    assert answer(store, {"type": "message", "source": {"type": "user"}}) is None
    assert answer(store, _event(kind="unfollow")) is None
    sticker = _event(kind="message", message={"type": "sticker"})
    assert (answer(store, sticker) or "").startswith("ตอนนี้อ่านได้เฉพาะข้อความ")


def test_webhook_replies_and_rejects_bad_signature(store):
    sent: list[tuple[str, str]] = []
    client = TestClient(
        create_app(store, SECRET, lambda token, text: sent.append((token, text)))
    )
    assert client.get("/health").json() == {"status": "ok"}

    body = json.dumps({"events": [_event(ROOM), _event(ROOM, source="group")]}).encode()
    assert (
        client.post(
            "/webhook", content=body, headers={"x-line-signature": "bad"}
        ).status_code
        == 401
    )
    assert sent == []

    response = client.post(
        "/webhook", content=body, headers={"x-line-signature": _sign(body)}
    )
    assert response.status_code == 200
    assert len(sent) == 1 and sent[0][0] == "tok" and "บันทึกห้อง #1" in sent[0][1]


def test_webhook_survives_line_errors(store):
    def fail(token: str, text: str) -> None:
        raise httpx.ConnectError("down")

    client = TestClient(create_app(store, SECRET, fail))
    body = json.dumps({"events": [_event(ROOM)]}).encode()
    assert (
        client.post(
            "/webhook", content=body, headers={"x-line-signature": _sign(body)}
        ).status_code
        == 200
    )
    assert len(store.listings("U1")) == 1


def test_create_app_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", SECRET)
    monkeypatch.setenv("COAGENT_DB", str(tmp_path / "c.db"))
    client = TestClient(create_app())
    body = json.dumps({"events": []}).encode()
    assert (
        client.post(
            "/webhook", content=body, headers={"x-line-signature": _sign(body)}
        ).status_code
        == 200
    )


def test_line_reply_posts_to_line(monkeypatch):
    calls = []

    def fake_post(url, headers, json, timeout):
        calls.append((url, headers, json))
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    line_reply("token-x")("tok", "สวัสดี")
    url, headers, payload = calls[0]
    assert url.endswith("/message/reply")
    assert headers["Authorization"] == "Bearer token-x"
    assert payload == {
        "replyToken": "tok",
        "messages": [{"type": "text", "text": "สวัสดี"}],
    }
