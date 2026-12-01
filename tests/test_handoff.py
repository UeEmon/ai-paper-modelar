"""SenroLab からの手渡し（/v1/handoffs と公開の /s/<id>）"""
import time

from fastapi.testclient import TestClient

from app import handoff
from app.main import app
from tests.test_senrolab import CUBE_OBJ

client = TestClient(app)
TOKEN = "t" * 40
AUTH = {"Authorization": "Bearer " + TOKEN}


def payload(**extra):
    b = {"source": "senrolab", "scale": "1/150",
         "object": {"name": "給水塔", "kind": "landmark", "length": 40, "width": 30, "height": 25, "note": ""},
         "notice": "SenroLab のシミュレーション上の仮オブジェクトです。"}
    b.update(extra)
    return b


def create(monkeypatch, **extra):
    monkeypatch.setenv("PAPERCRAFT_API_TOKEN", TOKEN)
    res = client.post("/v1/handoffs", json=payload(**extra), headers=AUTH)
    assert res.status_code == 201, res.text
    return res.json()


def test_creating_needs_the_token(monkeypatch):
    monkeypatch.setenv("PAPERCRAFT_API_TOKEN", TOKEN)
    assert client.post("/v1/handoffs", json=payload()).status_code == 401


def test_page_data_and_simple_nets(monkeypatch):
    made = create(monkeypatch)
    assert made["path"] == "/s/" + made["id"] and len(made["id"]) >= 20
    page = client.get(made["path"])
    assert page.status_code == 200 and "紙で作ろう" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    data = client.get(made["path"] + "/data").json()
    assert data["name"] == "給水塔" and data["has_model"] is False
    nets = client.get(made["path"] + "/nets?shape=model&paper=A3").json()
    # 3Dモデルがなければ、かんたんな形で作る
    assert nets["shape"] == "simple" and nets["paper"] == "A3" and nets["pages"]


def test_model_shape_uses_the_mesh_and_is_cached(monkeypatch):
    made = create(monkeypatch, obj=CUBE_OBJ)
    assert client.get(made["path"] + "/data").json()["has_model"] is True
    first = client.get(made["path"] + "/nets?shape=model&paper=A3").json()
    assert first["shape"] == "model" and first["paper"] == "A4"
    assert 'data-page="assembly-guide"' in first["pages"][0]
    assert client.get(made["path"] + "/nets?shape=model").json() == first
    assert len(handoff._store[made["id"]].nets) == 1


def test_unknown_or_expired_id_is_404(monkeypatch):
    assert client.get("/s/nope/data").status_code == 404
    made = create(monkeypatch)
    handoff._store[made["id"]].created_at = time.time() - handoff.TTL - 1
    res = client.get(made["path"] + "/nets")
    assert res.status_code == 404
    # ページ自体は出して、中で案内する
    assert client.get(made["path"]).status_code == 200
