"""The bot keeps what it tells agents: contacts are hidden, old posts go. All data is made up."""

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from property.coagent import Listing, line_bot, parse_post, redact
from property.coagent.ai import to_post
from property.coagent.bot import handle_text
from property.coagent.line_bot import create_app
from property.coagent.parse import parse_money
from property.coagent.store import Store


# --- formats people really type --------------------------------------------------


@pytest.mark.parametrize(
    "phone",
    [
        "0812345678",
        "081-234-5678",
        "081 2345678",
        "08-1234-5678",
        "08 1234 5678",
        "0 8123 45678",
        "081 - 234 - 5678",
        "081–234–5678",
        "08 12 34 56 78",
        "(081) 234-5678",
        "02-123-4567",
        "+66 81 234 5678",
        "+66 (0)81-234-5678",
        "+6621234567",
        "66812345678",
        "66 81 234 5678",
        "66-81-234-5678",
        "(66) 81 234 5678",
        "66 2 123 4567",
        "08-12-34-5678",
        "+65 9123 4567",
        "๐๘๑-๒๓๔-๕๖๗๘",
    ],
)
def test_phone_is_hidden(phone):
    text = redact(f"สนใจโทร {phone} ค่ะ")
    assert "[เบอร์ถูกซ่อน]" in text
    assert not any(c.isdigit() for c in text)


@pytest.mark.parametrize(
    "contact",
    [
        "Line: fake_ploy",
        "Line ID: @fake_ploy",
        "Line ID = fake_ploy",
        "LINE OA: @fake_ploy",
        "Line/WhatsApp: fake_ploy",
        "Line 👉 fake_ploy",
        "Line (fake_ploy)",
        "แอดไลน์ได้ที่ fake_ploy",
        "ไลน์ไอดี fake_ploy",
        "ไอดี: fake_ploy",
        "ทัก @fake_ploy",
        "https://line.me/ti/p/~fake_ploy",
        "line.me/R/ti/p/@fake_ploy",
        "https://lin.ee/fake_ploy",
    ],
)
def test_line_contact_is_hidden(contact):
    text = redact(f"ห้องสวย {contact} ค่ะ")
    assert "[ไลน์ถูกซ่อน]" in text
    assert "ploy" not in text and "fake" not in text


@pytest.mark.parametrize("word", ["ทัก", "แอด"])
def test_handle_right_after_a_thai_word_is_hidden(word):
    assert redact(f"{word}@fake_ploy ค่ะ") == f"{word}[ไลน์ถูกซ่อน] ค่ะ"


@pytest.mark.parametrize(
    "first",
    [
        "+66 81 234 5678",
        "+66 2 123 4567",
        "+65 9123 4567",
        "081 234 5678",
        "02 123 4567",
    ],
)
def test_two_phones_side_by_side_are_both_hidden(first):
    hidden = "[เบอร์ถูกซ่อน]"
    assert redact(f"{first} 082-345-6789") == f"{hidden} {hidden}"


def test_foreign_phone_with_a_group_starting_with_zero():
    assert redact("+44 20 7946 0958") == "[เบอร์ถูกซ่อน]"


def test_numbered_phones_are_hidden():
    assert redact("1.081-234-5678") == "1.[เบอร์ถูกซ่อน]"


def test_phone_given_as_line_id_is_hidden_whole():
    assert not any(c.isdigit() for c in redact("Line: 081 234 5678"))


@pytest.mark.parametrize(
    "text",
    [
        "ค่าเช่า 15,000 บาท มัดจำ 30,000 ขนาด 35 ตร.ม. ชั้น 21",
        "งบ 12,000-15,000 เข้าอยู่ 01-01-2570 35 ตร.ม.",
        "นัดดูห้อง 09.00-20.00 15,000 บาท",
        "Sukhumvit 66 15000-18000 บาท",
        "Condo The Line Sukhumvit 101",
        "Aspire @Ratchada @BTS ใกล้ @15000",
        "Aspire @Phrom Phong และ @Phra Khanong",
        "คอนโด เดอะไลน์ Asoke",
        "ว่าง 01.02.25 8500 บาท",
        "ว่าง 01.02.25 - 8500 บาท",
        "ให้เช่า @12000-15000 หรือ @15k-18k",
        "Sukhumvit 66 25000-28000 บาท",
        "ว่าง 15-02-25 12000 บาท",
        "[เบอร์ถูกซ่อน] [ไลน์ถูกซ่อน]",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert redact(text) == text


def test_wider_phone_formats_do_not_eat_the_rent():
    assert parse_money("08 1234 5678 ค่าเช่า 15,000 บาท") == (15_000, 15_000)


# --- the project name ------------------------------------------------------------


@pytest.mark.parametrize("contact", ["081-234-5678", "Line fake_ploy"])
def test_project_name_carries_no_contact(contact):
    store = Store(":memory:")
    reply = handle_text(store, "a", f"ให้เช่าคอนโด Fake Tower {contact}")
    saved = store.listings("a")[0]
    assert saved.project == "Fake Tower"
    for shown in (reply, saved.text):
        assert "5678" not in shown and "fake_ploy" not in shown


def test_project_name_cut_short_leaves_no_part_of_a_phone():
    room = parse_post(f"ให้เช่าคอนโด {'Fake ' * 10}081-234-5678", "#1")
    assert room is not None and room.project
    assert not any(c.isdigit() for c in room.project)


def test_project_the_line_is_still_read():
    room = parse_post("ให้เช่าคอนโด The Line Sukhumvit 101 ราคา 20,000", "#1")
    assert room is not None and room.project == "The Line Sukhumvit 101"


def test_ai_project_name_carries_no_contact():
    post = to_post({"kind": "listing", "project": "Fake Tower 081-234-5678"}, None)
    assert post is not None and post.project == "Fake Tower [เบอร์ถูกซ่อน]"


# --- the store -------------------------------------------------------------------


def test_store_never_writes_a_contact(tmp_path):
    path = str(tmp_path / "c.db")
    saved = Store(path).add(
        "a", Listing(source="x", text="โทร 081-234-5678", project="T 081-234-5678")
    )
    raw = sqlite3.connect(path).execute("SELECT data FROM posts").fetchone()[0]
    assert "5678" not in raw
    assert "5678" not in saved.text and "5678" not in (saved.project or "")


def test_posts_saved_before_the_fix_are_read_and_hidden(tmp_path):
    path = str(tmp_path / "c.db")
    Store(path)
    data = dict(
        text="ให้เช่า Fake Tower 08 1234 5678",
        price_thb=12_000,
        size_sqm=30.0,
        bedrooms=1,
        floor=5,
        project="Fake Tower 081-234-5678",
        areas=["on nut"],
        pets=None,
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO posts (owner, kind, data, created_at) VALUES (?, ?, ?, ?)",
            ("a", "listing", json.dumps(data), time.time()),
        )
    store = Store(path)
    room = store.listings("a")[0]
    assert (room.price_thb, room.floor, room.areas) == (
        12_000,
        5,
        frozenset({"on nut"}),
    )
    assert room == store.get("a", 1)
    assert room.project == "Fake Tower [เบอร์ถูกซ่อน]"
    assert "5678" not in handle_text(store, "a", "ดู #1")


def _wait_until_empty(store):
    deadline = time.monotonic() + 5
    while store.listings("a") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert store.listings("a") == []


def test_old_posts_go_without_anyone_saving_a_new_one(monkeypatch):
    monkeypatch.setattr(line_bot, "PURGE_SECONDS", 0.01, raising=False)
    store = Store(":memory:", keep_days=60)
    old = time.time() - 61 * 86_400
    store.add("a", Listing(source="x", text="old"), now=old)
    with TestClient(create_app(store, "s")):
        _wait_until_empty(store)
        store.add("a", Listing(source="x", text="old"), now=old)  # while running
        _wait_until_empty(store)
