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
