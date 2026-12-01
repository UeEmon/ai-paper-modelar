"""かんたんな形の展開図: 用紙に収まる・のりしろ・部品番号・つくりかた・やさしい言葉"""
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.senrolab import SimObject, build_parts, usable

client = TestClient(app)
KINDS = ["tunnel", "bridge", "viaduct", "station", "platform", "building", "landmark", "mountain", "water",
         "vehicle", "other"]


def body(**obj):
    o = {"name": "テスト", "kind": "tunnel", "length": 248, "width": 60, "height": 40, "note": ""}
    o.update(obj)
    return {"source": "senrolab", "scale": "1/150", "paper": "A4", "object": o, "notice": "仮オブジェクトです。"}


@pytest.mark.parametrize("kind", KINDS)
def test_steps_and_numbers(kind):
    data = client.post("/v1/nets", json=body(kind=kind, height=30)).json()
    assert len(data["steps"]) >= 3 and data["parts"] >= 1
    joined = "".join(data["pages"])
    assert "つくりかた" in data["pages"][-1]
    assert "①" in joined
    for word in ("坑口", "橋げた", "（妻）", "側壁"):
        assert word not in joined


@pytest.mark.parametrize("size", [(150, 120, 60), (300, 200, 120), (80, 60, 30)])
def test_mountain_fits_paper_and_has_tabs(size):
    L, W, H = size
    parts, warnings, steps = build_parts(SimObject(name="山", kind="mountain", length=L, width=W, height=H), "A4")
    max_w, max_h = usable("A4")
    if L <= 150:
        assert all(p.w <= max_w and p.h <= max_h for p in parts), [(p.label, p.w, p.h) for p in parts]
    assert len(parts) in (3, 5)
    svg = "".join(p.draw(0, 0) for p in parts)
    assert 'class="tab"' in svg


def test_tunnel_portal_has_tabs_and_arch():
    data = client.post("/v1/nets", json=body(length=120, width=60, height=40)).json()
    page = "".join(data["pages"])
    assert "トンネルの入口（手前）" in page and "丸く曲げて" in "".join(data["steps"])
    assert page.count('class="tab"') >= 10


def test_long_band_keeps_windows_in_each_piece():
    data = client.post("/v1/nets", json=body(kind="vehicle", length=133, width=19, height=26)).json()
    page = data["pages"][0]
    assert "車体" in page and "（1/2）" in page
    assert re.search(r'<svg x="[^"]+" y="[^"]+" width="[^"]+" height="[^"]+" viewBox="152', page)


def test_landmark_has_pointed_roof():
    data = client.post("/v1/nets", json=body(kind="landmark", length=40, width=40, height=80)).json()
    assert "とんがり屋根" in "".join(data["pages"])
