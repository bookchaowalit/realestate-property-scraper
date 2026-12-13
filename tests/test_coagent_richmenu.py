"""Offline tests for the rich menu: layout, drawing and the LINE calls (faked)."""

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from property.coagent import richmenu


def test_definition_covers_the_banner_without_gaps():
    menu = richmenu.definition("@abc")
    areas = menu["areas"]
    assert len(areas) == 6
    assert (
        sum(a["bounds"]["width"] * a["bounds"]["height"] for a in areas) == 2500 * 1686
    )
    assert all(len(a["action"]["label"]) <= 20 for a in areas)
    assert areas[-1]["action"]["uri"] == "https://line.me/R/nv/recommendOA/@abc"
    assert len(menu["chatBarText"]) <= 14


def test_draw_makes_a_banner_under_one_megabyte(tmp_path):
    image_module = pytest.importorskip("PIL.Image")
    out = tmp_path / "menu.png"
    richmenu.main(["draw", str(out)])
    with image_module.open(out) as image:
        assert image.size == (2500, 1686)
    assert out.stat().st_size < richmenu.MAX_IMAGE_BYTES


class FakeLine:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def _response(self, method, url, payload=None):
        self.calls.append((method, url))
        return httpx.Response(
            200, json=payload or {}, request=httpx.Request(method, url)
        )

    def post(self, url, headers, json=None, content=None, timeout=None):
        if url.endswith("/richmenu"):
            return self._response("POST", url, {"richMenuId": "new"})
        return self._response("POST", url)

    def get(self, url, headers, timeout=None):
        return self._response(
            "GET", url, {"richmenus": [{"richMenuId": "old"}, {"richMenuId": "new"}]}
        )

    def delete(self, url, headers, timeout=None):
        return self._response("DELETE", url)


def test_install_replaces_the_old_menu(monkeypatch):
    fake = FakeLine()
    monkeypatch.setattr(httpx, "post", fake.post)
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "delete", fake.delete)
    assert richmenu.install("tok", b"\x89PNG....") == "new"
    urls = [url for _, url in fake.calls]
    assert urls[0].endswith("/richmenu/validate")
    assert "https://api-data.line.me/v2/bot/richmenu/new/content" in urls
    assert urls[-2].endswith("/richmenu/list")
    assert fake.calls[-1] == ("DELETE", "https://api.line.me/v2/bot/richmenu/old")


def test_install_rejects_big_pictures_and_needs_a_token(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        richmenu.install("tok", b"x" * 1_000_001)
    picture = tmp_path / "m.jpg"
    picture.write_bytes(b"jpg")
    monkeypatch.delenv("LINE_CHANNEL_ACCESS_TOKEN", raising=False)
    assert richmenu.main(["install", str(picture)]) == 2
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(
        richmenu, "install", lambda token, image, oa: f"{token}:{len(image)}:{oa}"
    )
    assert richmenu.main(["install", str(picture), "--oa", "@x"]) == 0
