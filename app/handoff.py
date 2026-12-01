"""SenroLab からの手渡し（公開の印刷ページ）。

1. SenroLab のサーバーが内部ネットワークで POST /v1/handoffs（トークン必須）に仮オブジェクトを預ける
2. 返した id のページ https://papercraft.<ドメイン>/s/<id> を、SenroLab が利用者のブラウザで開く
3. ページは GET /s/<id>/nets で展開図を作り、利用者が印刷する

インターネットに出すのは /s/ と /health だけ（oracle-cloud-deploy の Caddy で絞る）。
id は推測できない乱数で、預かった物はメモリにだけ置き、24時間で消える。
展開図は id・用紙・形ごとに1回だけ作って覚えておく（同じページを何度開いても計算しない）。
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from . import paper_shape
from .mesh_unfolder import MeshError
from .prism_nets import prism_nets
from .senrolab import (
    KIND_LABELS, TOO_MANY_PAGES, MeshNetsRequest, MeshObject, NetsRequest, SimObject, check_token, generate,
    generate_mesh,
)

router = APIRouter()

TTL = 24 * 3600
MAX_HANDOFFS = 200
MAX_OBJ = 1024 * 1024
HERE = Path(__file__).resolve().parent


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["senrolab"]
    scale: Literal["1/150"] = "1/150"
    object: SimObject
    obj: str = Field(default="", max_length=MAX_OBJ, description="任意。置いた大きさに合わせた OBJ（mm、Y が高さ）")
    mtl: str = Field(default="", max_length=256 * 1024)
    notice: str = Field(default="", max_length=300)


@dataclass
class Handoff:
    id: str
    created_at: float
    req: HandoffRequest
    nets: dict[tuple[str, str], dict] = field(default_factory=dict)

    @property
    def expires_at(self) -> int:
        return round(self.created_at + TTL)


_store: dict[str, Handoff] = {}
_lock = threading.Lock()


def _prune(now: float) -> None:
    for key, item in list(_store.items()):
        if now - item.created_at >= TTL:
            _store.pop(key, None)


def _get(handoff_id: str) -> Handoff:
    with _lock:
        _prune(time.time())
        item = _store.get(handoff_id)
    if item is None:
        raise HTTPException(404, "このページの期限が切れました。SenroLab でもう一度「紙で作る」を押してください")
    return item


@router.post("/v1/handoffs", status_code=201)
def create_handoff(req: HandoffRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    now = time.time()
    with _lock:
        _prune(now)
        if len(_store) >= MAX_HANDOFFS:
            oldest = min(_store.values(), key=lambda h: h.created_at)
            _store.pop(oldest.id, None)
        item = Handoff(secrets.token_urlsafe(18), now, req)
        _store[item.id] = item
    return {"id": item.id, "path": f"/s/{item.id}", "expires_at": item.expires_at}


@router.get("/s/{handoff_id}", response_class=HTMLResponse, include_in_schema=False)
def page(handoff_id: str):
    # 期限切れでもページは出し、中で「もう一度押して」と案内する
    html = (HERE / "static" / "senrolab.html").read_text(encoding="utf-8")
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
    })


@router.get("/s/{handoff_id}/data")
def data(handoff_id: str):
    item = _get(handoff_id)
    o = item.req.object
    return {
        "name": o.name, "kind": o.kind, "kind_label": KIND_LABELS[o.kind],
        "length": o.length, "width": o.width, "height": o.height,
        "has_model": bool(item.req.obj), "expires_at": item.expires_at,
    }


#: 難しさ。子供向け・大人向けは「つつ（角柱）」、忠実再現は3Dモデルの形のまま（作れなければ外側の殻）
Level = Literal["kids", "adult", "faithful"]
#: 前の版の shape（easy / model / simple）
SHAPE_TO_LEVEL = {"easy": "adult", "model": "faithful"}


def _faithful(r: HandoffRequest) -> dict:
    o = r.object

    def mesh(obj: str) -> dict:
        return generate_mesh(MeshNetsRequest(
            source="senrolab", object=MeshObject(name=o.name, kind=o.kind, note=o.note),
            obj=obj, mtl=r.mtl, notice=r.notice))

    # 閉じた形（三角形3,000以下）なら、そのまま展開する
    try:
        _, faces, _ = paper_shape.parse_obj_text(r.obj)
        closed = len(faces) <= 3000 and paper_shape.is_closed_manifold(faces)
    except MeshError:
        closed = False
    if closed:
        try:
            return mesh(r.obj)
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
    # 細かすぎる・閉じていないモデル（RTM など）は、升目で外側の殻を作ってから展開する
    try:
        shell = paper_shape.faithful_shell(r.obj)
    except MeshError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        result = mesh(shell)
    except HTTPException as exc:
        if exc.detail == TOO_MANY_PAGES:
            raise HTTPException(422, "「忠実再現」では展開図が20枚を超えます。「大人向け」「子供向け」を選ぶか、"
                                     "置く大きさを小さくしてください") from exc
        raise
    result["warnings"] = ["細かい所は 約1〜3mm の升目の大きさで まとめました（階段のような形になる所があります）"] + result["warnings"]
    return result


@router.get("/s/{handoff_id}/nets")
def nets(handoff_id: str, paper: Literal["A4", "A3"] = Query("A4"),
         level: Level | None = Query(None),
         shape: Literal["model", "easy", "simple"] | None = Query(None)):
    item = _get(handoff_id)
    r = item.req
    if level is None:
        level = SHAPE_TO_LEVEL.get(shape or "", "kids")
    kind = "simple" if shape == "simple" or not r.obj else level
    if kind == "faithful":
        paper = "A4"
    key = (kind, paper)
    cached = item.nets.get(key)
    if cached is not None:
        return cached
    o = r.object
    if kind == "faithful":
        result = _faithful(r)
    elif kind in ("kids", "adult"):
        result = prism_nets(o.name, o.kind, r.obj, r.mtl, paper, r.notice, kind)
    else:
        result = generate(NetsRequest(source="senrolab", paper=paper, object=r.object, notice=r.notice))
    shape_name = {"faithful": "model", "kids": "easy", "adult": "easy"}.get(kind, "simple")
    result = {**result, "level": level if kind != "simple" else "simple", "shape": shape_name, "paper": paper}
    item.nets[key] = result
    return result
