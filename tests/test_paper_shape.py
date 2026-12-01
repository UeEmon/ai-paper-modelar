"""「紙で作りやすい形」: 細かい・閉じていない3Dモデル（RTM の車両・設置物など）を、つつ＋ふた2枚にする"""
import time

import numpy as np
import trimesh
from fastapi.testclient import TestClient

from app.main import app
from app.paper_shape import build_prism

client = TestClient(app)


def obj_of(meshes):
    lines, off = [], 0
    for m, mat in meshes:
        lines += [f"v {x} {y} {z}" for x, y, z in m.vertices]
        lines.append(f"usemtl {mat}")
        lines += [f"f {a + off + 1} {b + off + 1} {c + off + 1}" for a, b, c in m.faces]
        off += len(m.vertices)
    return "\n".join(lines) + "\n"


def train_car(sections=24):
    """重なった部品と、閉じていない屋根でできた電車（RTM の車両に似せた物）"""
    body = trimesh.creation.box((133, 18, 19))
    body.apply_translation((0, 13, 0))
    roof = trimesh.creation.cylinder(radius=11, height=133, sections=sections)
    roof.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (0, 1, 0)))
    roof.apply_translation((0, 16, 0))
    roof.update_faces(roof.face_normals[:, 1] > -0.2)
    parts = [(body, "blue"), (roof, "grey")]
    for x in (-50, -40, 40, 50):
        w = trimesh.creation.cylinder(radius=3, height=16, sections=16)
        w.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (1, 0, 0)))
        w.apply_translation((x, 3, 0))
        parts.append((w, "wheel"))
    return obj_of(parts)


MTL = "newmtl blue\nKd 0.1 0.3 0.7\nnewmtl grey\nKd 0.6 0.6 0.6\nnewmtl wheel\nKd 0.2 0.2 0.2\n"


def test_train_becomes_prism_along_length():
    p = build_prism(train_car(), along_length=True)
    assert p.axis == 0 and abs(p.length - 133) < 0.5
    assert 3 <= len(p.polygon) <= 20
    assert "blue" in p.side_materials and "grey" in p.side_materials


def test_gable_house_keeps_roof_shape():
    walls = trimesh.creation.box((60, 30, 40))
    walls.apply_translation((0, 15, 0))
    r1 = trimesh.Trimesh([(-34, 28, -23), (34, 28, -23), (34, 45, 0), (-34, 45, 0)], [(0, 1, 2), (0, 2, 3)])
    r2 = trimesh.Trimesh([(-34, 28, 23), (-34, 45, 0), (34, 45, 0), (34, 28, 23)], [(0, 1, 2), (0, 2, 3)])
    p = build_prism(obj_of([(walls, "wall"), (r1, "roof"), (r2, "roof")]))
    assert p.axis == 0  # 棟の向きに押し出す → 断面は五角形くらい
    assert max(v for _, v in p.polygon) > 40
    assert "roof" in p.side_materials


def test_many_triangles_are_fast():
    obj = train_car(sections=600)  # 細かいモデル（三角形 数千）
    t = time.time()
    build_prism(obj)
    assert time.time() - t < 10


def test_handoff_easy_shape(monkeypatch):
    monkeypatch.delenv("PAPERCRAFT_API_TOKEN", raising=False)
    res = client.post("/v1/handoffs", json={
        "source": "senrolab",
        "object": {"name": "RTMの電車", "kind": "vehicle", "length": 133, "width": 19, "height": 27, "note": ""},
        "obj": train_car(), "mtl": MTL, "notice": "仮オブジェクトです。"})
    assert res.status_code == 201, res.text
    base = res.json()["path"]
    data = client.get(base + "/data").json()
    assert data["has_model"]
    kids = client.get(base + "/nets?level=kids&paper=A4").json()
    assert kids["level"] == "kids" and kids["parts"] == 3
    assert "ふたA" in "".join(kids["pages"]) and "子供向け" in kids["pages"][0] and "つくりかた" in kids["pages"][-1]
    adult = client.get(base + "/nets?level=adult&paper=A3").json()
    assert 'width="297mm"' in adult["pages"][0] and "大人向け" in adult["pages"][0]
    # 忠実再現: 閉じていないモデルでも、外側の殻にして展開する（A4 だけ）
    faithful = client.get(base + "/nets?level=faithful&paper=A3").json()
    assert faithful["level"] == "faithful" and faithful["paper"] == "A4" and faithful["parts"] >= 1
    assert "升目" in faithful["warnings"][0]
    # 前の版の shape も使える
    assert client.get(base + "/nets?shape=easy").json()["level"] == "adult"


def test_kids_outline_is_simpler_than_adult():
    obj = train_car()
    assert len(build_prism(obj, True, "kids").polygon) <= 8
    assert len(build_prism(obj, True, "kids").polygon) <= len(build_prism(obj, True, "adult").polygon)


def big_l_building():
    """RTM の大きなマンションのような、L字の高い建物（27×41×39cm）"""
    a = trimesh.creation.box((270, 390, 300))
    a.apply_translation((0, 195, 0))
    b = trimesh.creation.box((120, 390, 110))
    b.apply_translation((-75, 195, 205))
    return obj_of([(a, "c487830"), (b, "c484848")])


def test_big_building_caps_and_band_fit_the_paper(monkeypatch):
    from app.prism_nets import prism_nets
    from app.senrolab import usable
    obj = big_l_building()
    for paper in ("A4", "A3"):
        max_w, max_h = usable(paper)
        res = prism_nets("マンション", "other", obj, "", paper, "", "kids")
        assert not any("収まりません" in w for w in res["warnings"]), res["warnings"]
        assert "ふたA（1/" in "".join(res["pages"]) and "段目" in "".join(res["pages"])
        assert any("分かれています" in s for s in res["steps"])
        assert len(res["pages"]) <= 30
    a4 = prism_nets("マンション", "other", obj, "", "A4", "", "kids")
    a3 = prism_nets("マンション", "other", obj, "", "A3", "", "kids")
    assert len(a3["pages"]) < len(a4["pages"])
    assert any("A3 で印刷すると" in w for w in a4["warnings"])


def test_cap_split_keeps_the_area():
    from app.prism_nets import _area, _clip
    poly = [(0, 0), (300, 0), (300, 100), (100, 100), (100, 400), (0, 400)]
    pieces = [_clip(poly, x, y, x + 150, y + 200) for x in (0, 150) for y in (0, 200)]
    assert sum(abs(_area(p)) for p in pieces if p) == abs(_area(poly))
    assert [p for p in pieces if p] and not _clip(poly, 150, 200, 300, 400)


def test_faithful_too_big_says_what_to_do(monkeypatch):
    from app import handoff
    from fastapi import HTTPException
    from app.senrolab import TOO_MANY_PAGES

    def too_many(_req):
        raise HTTPException(422, TOO_MANY_PAGES)
    monkeypatch.setattr(handoff, "generate_mesh", too_many)
    monkeypatch.delenv("PAPERCRAFT_API_TOKEN", raising=False)
    res = client.post("/v1/handoffs", json={
        "source": "senrolab", "object": {"name": "マンション", "kind": "other", "length": 270, "width": 390,
                                          "height": 300, "note": ""}, "obj": big_l_building()})
    nets = client.get(res.json()["path"] + "/nets?level=faithful")
    assert nets.status_code == 422 and "大人向け" in nets.text


def test_pattern_shows_what_is_seen_from_outside():
    """横から見た窓（前の面だけに貼った青い板）が、帯のその面にだけ印刷される"""
    body = trimesh.creation.box((100, 60, 40))
    body.apply_translation((0, 30, 0))
    window = trimesh.creation.box((1, 20, 20))
    window.apply_translation((50.5, 30, 0))
    prism = build_prism(obj_of([(body, "wall"), (window, "glass")]), pattern=True)
    pat = prism.pattern
    assert pat is not None and pat.band.min() >= 0
    glass = pat.names.index("glass")
    seen = pat.band == glass
    assert prism.axis == 2 and 0.02 < seen.mean() < 0.3
    # 窓は1つの面（はばの 20mm）の中だけにあり、ふたには ほとんど出ない
    per_col = seen.sum(axis=0)
    win = int(25 / pat.pixel)
    best = max(per_col[c:c + win].sum() for c in range(len(per_col)))
    assert best >= per_col.sum() * 0.85  # 板のふちが となりの面に少し見えるのはよい
    assert all((cap == glass).mean() < 0.05 for cap in pat.caps)


def test_pattern_is_printed_as_an_image():
    from app.prism_nets import prism_nets
    body = trimesh.creation.box((100, 60, 40))
    body.apply_translation((0, 30, 0))
    window = trimesh.creation.box((30, 20, 1))
    window.apply_translation((0, 30, 20.5))
    mtl = "newmtl wall\nKd 0.8 0.8 0.8\nnewmtl glass\nKd 0.6 0.8 0.95\n"
    res = prism_nets("家", "building", obj_of([(body, "wall"), (window, "glass")]), mtl, "A4", "", "kids")
    svg = "".join(res["pages"])
    assert svg.count("data:image/png;base64,") >= 3 and "clip-path" in svg


def test_real_rtm_mansion():
    """RTM の本物のマンション（.ngto を SenroLab で OBJ にしたもの。三角形18,146・27×41×39cm）"""
    import gzip
    from pathlib import Path
    from app.prism_nets import prism_nets
    fx = Path(__file__).parent / "fixtures"
    obj = gzip.decompress((fx / "rtm_mansion.obj.gz").read_bytes()).decode()
    mtl = (fx / "rtm_mansion.mtl").read_text()
    res = prism_nets("マンション", "other", obj, mtl, "A3", "", "kids")
    assert len(res["pages"]) <= 12 and not any("収まりません" in w for w in res["warnings"])
    assert res["parts"] == 5  # 駐車場の台と、タワーの2段
    assert "data:image/png" in "".join(res["pages"])


def tower_on_lot():
    lot = trimesh.creation.box((300, 20, 200))
    lot.apply_translation((0, 10, 0))
    tower = trimesh.creation.box((120, 280, 90))
    tower.apply_translation((-60, 160, -40))
    return obj_of([(lot, "lot"), (tower, "tower")])


def test_tower_on_lot_is_built_in_two_steps():
    from app.paper_shape import build_shape
    blocks = build_shape(tower_on_lot(), detail="kids")
    assert len(blocks) == 2 and all(b.axis == 1 for b in blocks)
    lot, tower = blocks
    assert abs(lot.length - 20) < 8 and abs(tower.length - 280) < 8
    xs = [p[1] for p in tower.polygon]  # (u, v) = (z, x)
    assert abs((max(xs) - min(xs)) - 120) < 10
    assert blocks[0].fill_ratio > 0.75  # 升目（約7mm）で測るので、ぴったり1にはならない


def test_two_step_nets_show_where_to_glue():
    from app.prism_nets import prism_nets
    res = prism_nets("マンション", "building", tower_on_lot(), "", "A4", "", "kids")
    svg = "".join(res["pages"])
    assert res["parts"] == 5 and "ここに④の上の段" in svg and "下の段のまわりの帯" in svg
    assert "上の段のふたB" not in svg  # 上の段の床は作らない
    assert any("点線の わくに合わせて" in s for s in res["steps"])


def test_simple_shapes_stay_one_piece():
    from app.paper_shape import build_shape
    assert len(build_shape(train_car(), along_length=True)) == 1
    box = trimesh.creation.box((100, 60, 40))
    assert len(build_shape(obj_of([(box, "wall")]))) == 1
