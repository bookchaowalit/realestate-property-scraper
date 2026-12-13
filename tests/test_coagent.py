"""Offline tests for co-agent post parsing and room matching."""

import json
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from property.coagent import (
    Listing,
    PostKind,
    Request,
    classify,
    find_matches,
    match_one,
    parse_post,
    redact,
)
from property.coagent.cli import main, read_posts, split_posts
from property.coagent.parse import (
    parse_areas,
    parse_bedrooms,
    parse_floor,
    parse_money,
    parse_pets,
    parse_project,
    parse_size,
    same_project,
)

POSTS = ROOT / "tests" / "fixtures" / "coagent_posts.txt"


# --- money -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ค่าเช่า 15,000 บาท/เดือน", (15_000, 15_000)),
        ("Rent 45k/month", (45_000, 45_000)),
        ("งบ 12-15k", (12_000, 15_000)),
        ("งบ 15k-12k", (12_000, 15_000)),
        ("ราคา 1.5หมื่น", (15_000, 15_000)),
        ("฿9500", (9_500, 9_500)),
        ("งบไม่เกิน 10,000 บาท", (10_000, 10_000)),
        ("budget up to 40,000 THB", (40_000, 40_000)),
        ("ราคา 8 พัน", (8_000, 8_000)),
        ("9,500.-", (9_500, 9_500)),
    ],
)
def test_money_formats(text, expected):
    assert parse_money(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Sukhumvit 48 ใกล้ BTS",  # a soi number is not money
        "35 ตร.ม. ชั้น 21",  # size and floor are taken out first
        "โทร 081-234-5678",  # nor is a phone number
        "มัดจำ 30,000",  # a deposit is not the rent
        "เช่า 1 ปี",  # a lease length is below any rent
        "near BTS 300 m, 15 km to airport",
    ],
)
def test_not_money(text):
    assert parse_money(text) is None


def test_rent_word_wins_over_earlier_bare_amount():
    assert parse_money("ประกัน 1 เดือน 20,000 ค่าเช่า 18,000 บาท") == (18_000, 18_000)
    assert parse_money("ห้อง 1,200 ตร.ฟุต ราคา 25,000 บาท") == (25_000, 25_000)


# --- other fields ----------------------------------------------------------------


def test_size_floor_bedrooms():
    assert parse_size("35 ตร.ม.") == 35
    assert parse_size("28.5 sqm") == 28.5
    assert parse_size("ไม่ระบุ") is None
    assert parse_floor("ชั้น 21") == 21
    assert parse_floor("18th floor") == 18
    assert parse_floor("floor 8") == 8
    assert parse_floor("ชั้นสูง วิวดี") is None
    assert parse_bedrooms("1 ห้องนอน 1 ห้องน้ำ") == 1
    assert parse_bedrooms("2 bedrooms") == 2
    assert parse_bedrooms("1b1b") == 1
    assert parse_bedrooms("ห้องนอน 2") == 2
    assert parse_bedrooms("Studio 28 sqm") == 0
    assert parse_bedrooms("ห้องสวย") is None


def test_pets():
    assert parse_pets("เลี้ยงสัตว์ได้") is True
    assert parse_pets("pet friendly") is True
    assert parse_pets("มีน้องแมว 1 ตัว") is True
    assert parse_pets("ลูกค้ามีแมว") is True
    assert parse_pets("เลี้ยงหมาเล็ก 1 ตัว") is True
    assert parse_pets("ห้ามเลี้ยงแมว") is False
    assert parse_pets("ห้ามเลี้ยงสัตว์") is False
    assert parse_pets("ไม่รับสัตว์เลี้ยง") is False  # contains รับสัตว์เลี้ยง, still a no
    assert parse_pets("No pets") is False
    assert parse_pets("ห้องสวย") is None


def test_areas():
    assert parse_areas("ใกล้ BTS อ่อนนุช") == {"on nut"}
    assert parse_areas("near BTS Thong Lo or Ekkamai") == {"thong lo", "ekkamai"}
    assert parse_areas("พระราม 9") == {"rama 9"}
    assert parse_areas("Rama9 / onnut") == {"rama 9", "on nut"}
    assert parse_areas("โรงเรียนนานาชาติ") == frozenset()
    assert parse_areas("variable safari") == frozenset()  # ari only as a word


def test_project():
    assert (
        parse_project("ให้เช่าคอนโด Life Sukhumvit 48 ใกล้ BTS พระโขนง")
        == "Life Sukhumvit 48"
    )
    assert (
        parse_project("Condo Rhythm Sukhumvit 36-38 near BTS")
        == "Rhythm Sukhumvit 36-38"
    )
    assert parse_project("โครงการ: Ideo Mobi ชั้น 12") == "Ideo Mobi"
    assert parse_project("หาคอนโดแถวอ่อนนุช") is None
    assert parse_project("ห้องสวยมาก") is None


def test_same_project():
    assert same_project("Life Sukhumvit 48", "life  sukhumvit-48")
    assert same_project("The Base Park West", "The Base Park West สุขุมวิท 77")
    assert not same_project("Life", "Life Sukhumvit 48")  # too short to count as inside
    assert not same_project("Ideo Mobi", "Rhythm 36")
    assert not same_project("-", "Rhythm 36")


def test_classify():
    assert classify("ให้เช่าคอนโด ค่าเช่า 15,000") is PostKind.LISTING
    assert classify("ลูกค้าต้องการเช่า งบ 15k") is PostKind.REQUEST
    assert classify("Looking for a condo, budget 20k") is PostKind.REQUEST
    assert classify("สวัสดีค่ะ") is PostKind.UNKNOWN


def test_redact_hides_contact():
    text = redact(
        "โทร 081-234-5678 หรือ +66 81 234 5678 Line: agent_ploy ไลน์ @condo.bkk"
    )
    assert "081" not in text and "5678" not in text
    assert "agent_ploy" not in text and "condo.bkk" not in text
    assert text.count("[เบอร์ถูกซ่อน]") == 2
    assert text.count("[ไลน์ถูกซ่อน]") == 2


def test_parse_post_shapes():
    room = parse_post(
        "ให้เช่า คอนโด X Tower 1 ห้องนอน 30 ตร.ม. ชั้น 5 ค่าเช่า 12,000 โทร 0812345678", "#1"
    )
    assert isinstance(room, Listing)
    assert (room.price_thb, room.bedrooms, room.size_sqm, room.floor) == (
        12_000,
        1,
        30,
        5,
    )
    assert "0812345678" not in room.text

    want = parse_post("ลูกค้าหาห้อง 1 ห้องนอน งบ 12-15k ขั้นต่ำ 30 ตร.ม.", "#2")
    assert isinstance(want, Request)
    assert (want.budget_min_thb, want.budget_max_thb, want.size_min_sqm) == (
        12_000,
        15_000,
        30,
    )

    single = parse_post("หาห้อง งบ 15,000", "#3")
    assert isinstance(single, Request)
    assert (single.budget_min_thb, single.budget_max_thb) == (None, 15_000)

    assert parse_post("สวัสดีค่ะ", "#4") is None
    forced = parse_post("สวัสดีค่ะ", "#4", kind=PostKind.LISTING)
    assert isinstance(forced, Listing) and forced.price_thb is None


# --- matching --------------------------------------------------------------------


def _room(**kw):
    return Listing(source=kw.pop("source", "#r"), text="room", **kw)


def _want(**kw):
    return Request(source=kw.pop("source", "#q"), text="want", **kw)


def test_full_fit_scores_every_point():
    room = _room(
        price_thb=15_000,
        bedrooms=1,
        size_sqm=35,
        areas=frozenset({"on nut"}),
        pets=True,
    )
    want = _want(
        budget_max_thb=15_000,
        bedrooms=1,
        size_min_sqm=30,
        areas=frozenset({"on nut"}),
        pets=True,
    )
    match = match_one(room, want)
    assert match is not None
    assert match.score == 25 + 30 + 20 + 10 + 15
    assert "ย่านตรงกัน: on nut" in match.reasons


@pytest.mark.parametrize(
    ("room", "want"),
    [
        (_room(price_thb=16_000), _want(budget_max_thb=15_000)),  # 6.7% over budget
        (_room(bedrooms=1), _want(bedrooms=2)),
        (_room(size_sqm=25), _want(size_min_sqm=30)),
        (_room(pets=False, price_thb=10_000), _want(pets=True, budget_max_thb=12_000)),
        (_room(areas=frozenset({"silom"})), _want(areas=frozenset({"on nut"}))),
        (_room(), _want(areas=frozenset({"on nut"}))),  # room says nowhere
        (_room(price_thb=10_000), _want()),  # nothing to compare
    ],
)
def test_rooms_that_cannot_fit_are_left_out(room, want):
    assert match_one(room, want) is None


def test_unknown_facts_are_asked_not_held_against():
    room = _room(areas=frozenset({"on nut"}))
    want = _want(
        areas=frozenset({"on nut"}), budget_max_thb=15_000, bedrooms=1, pets=True
    )
    match = match_one(room, want)
    assert match is not None and match.score == 25
    assert match.reasons[1:] == (
        "ไม่ระบุราคา ต้องถาม",
        "ไม่ระบุจำนวนห้องนอน ต้องถาม",
        "ไม่ระบุเรื่องสัตว์เลี้ยง ต้องถาม",
    )


def test_slightly_over_budget_and_project_match():
    room = _room(price_thb=15_500, project="Life Sukhumvit 48")
    want = _want(budget_max_thb=15_000, project="life sukhumvit 48")
    match = match_one(room, want)
    assert match is not None and match.score == 30 + 30
    assert any("เกินงบเล็กน้อย" in r for r in match.reasons)


def test_find_matches_orders_by_score_then_price_and_limits():
    want = _want(areas=frozenset({"on nut"}), budget_max_thb=20_000, bedrooms=1)
    rooms = [
        _room(source="#a", areas=frozenset({"on nut"}), price_thb=18_000),
        _room(source="#b", areas=frozenset({"on nut"}), price_thb=19_000, bedrooms=1),
        _room(source="#c", areas=frozenset({"on nut"}), price_thb=17_000),
        _room(source="#d", areas=frozenset({"silom"}), price_thb=10_000, bedrooms=1),
    ]
    result = find_matches(rooms, [want], limit=2)
    assert [m.listing.source for m in result["#q"]] == ["#b", "#c"]


# --- end to end on the sample posts ----------------------------------------------


def test_split_posts():
    assert split_posts("a\n---\n\nb\n-----\n  \n---\n") == ["a", "b"]


def test_sample_posts_end_to_end():
    listings, requests, unread = read_posts(POSTS.read_text(encoding="utf-8"))
    assert [r.source for r in listings] == ["#1", "#2", "#3", "#4"]
    assert [r.source for r in requests] == ["#5", "#6", "#7"]
    assert unread == ["#8"]

    by_source = {room.source: room for room in listings}
    assert by_source["#1"].price_thb == 15_000  # not the 30,000 deposit
    assert by_source["#1"].project == "Life Sukhumvit 48"
    assert by_source["#2"].bedrooms == 0 and by_source["#2"].pets is False
    assert by_source["#3"].price_thb == 45_000 and by_source["#3"].floor == 18

    matches = find_matches(listings, requests)
    # The cat owner gets #1 only: studio #2 takes no pets.
    assert [m.listing.source for m in matches["#5"]] == ["#1"]
    assert matches["#5"][0].score == 25 + 30 + 20 + 15
    assert matches["#6"] == []  # Rhythm is 45k against a 40k budget
    assert [m.listing.source for m in matches["#7"]] == ["#2"]


def test_cli_report_and_json(capsys):
    assert main([str(POSTS)]) == 0
    out = capsys.readouterr().out
    assert "อ่านได้ 4 ห้อง, 3 ความต้องการ" in out
    assert "อ่านไม่ออกว่าเป็นห้องหรือความต้องการ: #8" in out
    assert "ยังไม่มีห้องที่ตรง" in out
    assert "081-234-5678" not in out and "agent_ploy" not in out

    assert main([str(POSTS), "--json", "--limit", "1"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unread"] == ["#8"]
    first = data["requests"][0]
    assert first["matches"][0]["listing"]["source"] == "#1"
    assert first["request"]["areas"] == ["on nut", "phra khanong"]


def test_module_entry_point(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["coagent", str(POSTS)])
    with pytest.raises(SystemExit) as stop:
        runpy.run_module("property.coagent", run_name="__main__")
    assert stop.value.code == 0
    assert "ความต้องการ #5" in capsys.readouterr().out
