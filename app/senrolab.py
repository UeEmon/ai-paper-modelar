"""SenroLab 連携: 仮オブジェクト1個の展開図（実寸SVG）を作る API。

仕様は docs/senrolab/openapi.yaml。
- POST /v1/nets: 種類と寸法（1/150 に縮めた後の mm）から、用紙ごとの SVG を返す
- POST /v1/mesh-nets: SenroLab で形を付けた3Dモデル（OBJ、模型の mm）を、その形のまま展開して返す
- GET  /health : 死活確認

駅舎・建物（station, building）は、この Web アプリの切妻屋根の建物の部品（generator.py）を、用紙に詰めて並べる。
用紙に収まらない大きさのときは、平らな屋根の箱形にする。
トンネル・鉄橋・高架橋・ホーム・名所・山・水面などは、この部品の作り方で作る。
"""
from __future__ import annotations

import hmac
import math
import os
from typing import Literal
from xml.sax.saxutils import escape

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import generator, mesh_guide
from .generator import ModelSpec
from .mesh_unfolder import MAX_MESH_BYTES, MeshError, load_mesh, parse_mtl, unfold

router = APIRouter()

Kind = Literal["tunnel", "bridge", "viaduct", "station", "platform", "building", "landmark", "mountain", "water", "vehicle", "other"]
Paper = Literal["A4", "A3"]

KIND_LABELS = {
    "tunnel": "トンネル",
    "bridge": "鉄橋",
    "viaduct": "高架橋",
    "station": "駅舎",
    "platform": "ホーム",
    "building": "建物",
    "landmark": "名所・ランドマーク",
    "mountain": "山・丘",
    "water": "川・海・湖",
    "vehicle": "車両",
    "other": "その他",
}

#: 用紙（縦置き、mm）
PAPERS = {"A4": (210.0, 297.0), "A3": (297.0, 420.0)}
MARGIN = 8.0
HEADER = 18.0
TAB = 6.0
GAP = 4.0
#: トンネルの内側に必要な高さ(mm)。Nゲージの車両（レール面から約25mm）が通る高さ
TUNNEL_MIN_HEIGHT = 30.0
TUNNEL_MIN_WIDTH = 40.0
MAX_PAGES = 20
TOO_MANY_PAGES = "展開図が20枚を超えます。3Dモデルを小さくするか、形を簡単にしてください"
SCALE = 150

COLORS = {
    "tunnel": "#d9cbb8",
    "bridge": "#c9d3de",
    "viaduct": "#d6d6d0",
    "station": "#efe4cf",
    "platform": "#dcd7cb",
    "building": "#e9e1d2",
    "landmark": "#e6dcef",
    "mountain": "#cfe0c2",
    "water": "#bfdcf2",
    "vehicle": "#dfe6ec",
    "other": "#e8e8e8",
}


class SimObject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    kind: Kind
    length: float = Field(ge=1, le=2000, description="線路に沿った方向の長さ(mm)")
    width: float = Field(ge=1, le=800, description="線路と直角の方向の幅(mm)")
    height: float = Field(ge=0, le=400, description="高さ(mm)")
    note: str = Field(default="", max_length=200)


class NetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["senrolab"]
    scale: Literal["1/150"] = "1/150"
    paper: Paper = "A4"
    object: SimObject
    notice: str = Field(default="", max_length=300)


def f(n: float) -> str:
    return f"{round(n, 2):g}"


def pts(points) -> str:
    return " ".join(f"{f(a)},{f(b)}" for a, b in points)


def usable(paper: str) -> tuple[float, float]:
    w, h = PAPERS[paper]
    return w - MARGIN * 2, h - MARGIN * 2 - HEADER


def circled(n: int) -> str:
    """部品の番号（①〜⑳）"""
    return chr(0x2460 + n - 1) if 1 <= n <= 20 else f"({n})"


class Part:
    """用紙に並べる部品。draw(x, y) が SVG の断片を返す"""

    def __init__(self, label: str, w: float, h: float, draw):
        self.label, self.w, self.h, self._draw = label, w, h, draw

    def draw(self, x: float, y: float) -> str:
        return self._draw(x, y)


def _line(a, b, cls: str) -> str:
    return f'<line x1="{f(a[0])}" y1="{f(a[1])}" x2="{f(b[0])}" y2="{f(b[1])}" class="{cls}"/>'


def _tab(points) -> str:
    """のりしろ。色を塗り、外側の3辺だけ切り線にする（付け根は折り線で、別に描く）"""
    return (f'<polygon points="{pts(points)}" class="tab"/>'
            f'<polyline points="{pts(points)}" class="cut" fill="none"/>')


def _label(x: float, y: float, text: str, anchor: str = "start") -> str:
    return f'<text x="{f(x)}" y="{f(y)}" class="label" text-anchor="{anchor}">{escape(text)}</text>'


def grid_part(label, cols, rows, fill, tabs=None, decorate=None, bend_rows=()) -> Part:
    """長方形を格子に区切った部品（壁の帯・屋根・床など）。tabs は上下左右ののりしろ。
    bend_rows の段は折らずに丸く曲げる所（折り線を引かず、曲げる目安の線を薄く描く）"""
    tabs = tabs or {}
    W, H = sum(cols), sum(rows)
    tl = TAB if tabs.get("left") else 0
    tt = TAB if tabs.get("top") else 0
    tr = TAB if tabs.get("right") else 0
    tb = TAB if tabs.get("bottom") else 0

    def draw(x, y):
        ox, oy = x + tl, y + tt
        out = []
        for on, y0, d in ((tabs.get("top"), oy, -1), (tabs.get("bottom"), oy + H, 1)):
            if not on:
                continue
            cx = ox
            for c in cols:
                s = min(2, c / 4)
                out.append(_tab([(cx, y0), (cx + s, y0 + d * TAB), (cx + c - s, y0 + d * TAB), (cx + c, y0)]))
                cx += c
        s = min(2, H / 4)
        if tabs.get("left"):
            out.append(_tab([(ox, oy), (ox - TAB, oy + s), (ox - TAB, oy + H - s), (ox, oy + H)]))
        if tabs.get("right"):
            out.append(_tab([(ox + W, oy), (ox + W + TAB, oy + s), (ox + W + TAB, oy + H - s), (ox + W, oy + H)]))
        out.append(f'<rect x="{f(ox)}" y="{f(oy)}" width="{f(W)}" height="{f(H)}" fill="{fill}"/>')
        if decorate:
            out.append(decorate(ox, oy, W, H))
        # まわりの4辺: のりしろが付く辺は折り線、ほかは切り線
        corners = [(ox, oy), (ox + W, oy), (ox + W, oy + H), (ox, oy + H)]
        for side, (a, b) in zip(("top", "right", "bottom", "left"), zip(corners, corners[1:] + corners[:1])):
            out.append(_line(a, b, "fold" if tabs.get(side) else "cut"))
        cx = ox
        for c in cols[:-1]:
            cx += c
            out.append(_line((cx, oy), (cx, oy + H), "fold"))
        cy = oy
        for i, r in enumerate(rows):
            if i in bend_rows:
                for k in range(1, 6):
                    out.append(_line((ox, cy + r * k / 6), (ox + W, cy + r * k / 6), "bend"))
            cy += r
            if i < len(rows) - 1 and i not in bend_rows and i + 1 not in bend_rows:
                out.append(_line((ox, cy), (ox + W, cy), "fold"))
        out.append(_label(ox + 2, oy + 4, label))
        return "".join(out)

    return Part(label, tl + W + tr, tt + H + tb, draw)


def split_grid(label, cols, rows, fill, max_w, tabs=None, decorate=None, bend_rows=()) -> list[Part]:
    """横に長すぎる格子の部品を、用紙に収まる幅に分ける。分けた右端には貼り合わせ用ののりしろを付ける"""
    tabs = tabs or {}
    limit = max_w - (TAB if tabs.get("left") else 0) - TAB
    pieces: list[float] = []
    for c in cols:
        if c <= limit:
            pieces.append(c)
        else:
            n = math.ceil(c / limit)
            pieces += [c / n] * n
    total = (TAB if tabs.get("left") else 0) + sum(pieces) + (TAB if tabs.get("right") else 0)
    if total <= max_w:
        return [grid_part(label, pieces, rows, fill, tabs, decorate, bend_rows)]
    groups: list[list[float]] = []
    cur: list[float] = []
    w = 0.0
    for c in pieces:
        if cur and w + c > limit + 1e-9:
            groups.append(cur)
            cur, w = [], 0.0
        cur.append(c)
        w += c
    if cur:
        groups.append(cur)
    out = []
    whole, off = sum(pieces), 0.0
    for i, g in enumerate(groups):
        t = dict(tabs)
        t["left"] = tabs.get("left") if i == 0 else False
        t["right"] = True if i < len(groups) - 1 else tabs.get("right")
        piece_deco = None
        if decorate:
            # 帯全体の模様を描き、この部品の所だけを見せる（窓が切れ目でずれない）
            def piece_deco(ox, oy, w, h, off=off):
                return (f'<svg x="{f(ox)}" y="{f(oy)}" width="{f(w)}" height="{f(h)}" '
                        f'viewBox="{f(off)} 0 {f(w)} {f(h)}" overflow="hidden">{decorate(0, 0, whole, h)}</svg>')
        out.append(grid_part(f"{label}（{i + 1}/{len(groups)}）", g, rows, fill, t, piece_deco, bend_rows))
        off += sum(g)
    return out


def _tab_poly(a, b, inside, depth=TAB):
    """辺 a-b の、inside（面の中の点）と反対側に付けるのりしろ（台形）"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    if ((a[0] + b[0]) / 2 - inside[0]) * nx + ((a[1] + b[1]) / 2 - inside[1]) * ny < 0:
        nx, ny = -nx, -ny
    s = min(depth, length / 3)
    return [a, (a[0] + ux * s + nx * depth, a[1] + uy * s + ny * depth),
            (b[0] - ux * s + nx * depth, b[1] - uy * s + ny * depth), b]


def _centroid(poly):
    return sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)


def poly_part(label, faces, fill, tab_edges=(), decorate=None, label_at=None, tab_depth=TAB) -> Part:
    """平らな面をつないだ部品。faces は面ごとの点の並び（mm）。
    2つの面が共有する辺は折り線、tab_edges の辺はのりしろを付けて折り線、ほかの辺は切り線にする。
    decorate(dx, dy) は面の上に描く模様（座標は faces と同じで、dx, dy だけずらす）"""

    def key(p):
        return round(p[0], 2), round(p[1], 2)

    owners: dict[frozenset, list] = {}
    for i, face in enumerate(faces):
        for j in range(len(face)):
            a, b = face[j], face[(j + 1) % len(face)]
            owners.setdefault(frozenset((key(a), key(b))), []).append((i, a, b))
    wanted = {frozenset((key(a), key(b))) for a, b in tab_edges}
    cuts, folds, tabs = [], [], []
    for k, own in owners.items():
        i, a, b = own[0]
        if len(own) > 1:
            folds.append((a, b))
        elif k in wanted:
            folds.append((a, b))
            tabs.append(_tab_poly(a, b, _centroid(faces[i]), tab_depth))
        else:
            cuts.append((a, b))
    every = [p for poly in faces + tabs for p in poly]
    x0, y0 = min(p[0] for p in every), min(p[1] for p in every)
    x1, y1 = max(p[0] for p in every), max(p[1] for p in every)
    lx, ly = label_at or _centroid(faces[0])

    def draw(x, y):
        dx, dy = x - x0, y - y0

        def move(poly):
            return [(px + dx, py + dy) for px, py in poly]

        out = [f'<polygon points="{pts(move(face))}" fill="{fill}"/>' for face in faces]
        out += [_tab(move(t)) for t in tabs]
        if decorate:
            out.append(decorate(dx, dy))
        out += [_line(*move([a, b]), "cut") for a, b in cuts]
        out += [_line(*move([a, b]), "fold") for a, b in folds]
        out.append(_label(lx + dx, ly + dy, label, "middle"))
        return "".join(out)

    return Part(label, x1 - x0, y1 - y0, draw)


def arch_outline(W: float, H: float, n: int = 10) -> list[tuple[float, float]]:
    """幅 W・高さ H で、上が半円のアーチ形（左下→左上→円弧→右上→右下）。y は下向き"""
    r = W / 2
    spring = r  # 半円の始まり（左右の壁の上の端）
    out = [(0.0, H), (0.0, spring)]
    for k in range(1, n):
        t = math.pi - math.pi * k / n
        out.append((r + r * math.cos(t), spring - r * math.sin(t)))
    out += [(W, spring), (W, H)]
    return out


def portal_part(label: str, W: float, H: float, fill: str, arched: bool) -> Part:
    """トンネルの入口の板。列車が通る穴を描き、まわりにのりしろを付ける（下ののりしろは台に貼る）"""
    outline = arch_outline(W, H) if arched else [(0.0, H), (0.0, 0.0), (W, 0.0), (W, H)]
    r = min(W / 2 - 4, 17) if arched else min(W - 8, 34) / 2
    cx = W / 2
    center = W / 2 if arched else max(H - min(H - 4, 42) + r, r + 2)
    hole_top = center

    def decorate(dx, dy):
        x, by, top = cx + dx, H + dy, hole_top + dy
        hole = (f"M{f(x - r)},{f(by)} L{f(x - r)},{f(top)} A{f(r)},{f(r)} 0 0 1 {f(x + r)},{f(top)} "
                f"L{f(x + r)},{f(by)} Z")
        ring = r + 3
        stones = (f'<path d="M{f(x - ring)},{f(by)} L{f(x - ring)},{f(top)} A{f(ring)},{f(ring)} 0 0 1 '
                  f'{f(x + ring)},{f(top)} L{f(x + ring)},{f(by)}" class="print" fill="none"/>')
        return stones + f'<path d="{hole}" fill="#3b3b3b" class="cut"/>'

    edges = list(zip(outline, outline[1:] + outline[:1]))
    return poly_part(label, [outline], fill, tab_edges=edges, decorate=decorate,
                     label_at=(W / 2, H + 3.6), tab_depth=5)


def hill_parts(number: int, L: float, W: float, H: float, fill: str, max_w: float, max_h: float) -> list[Part]:
    """山（四角すい台）: 上の面と4枚の斜面。できるだけ「上の面＋前後の斜面」を1枚にし、左右の斜面を別にする"""
    a, b = L * 0.45, W * 0.45
    sL = math.hypot(H, (W - b) / 2)  # 前後の斜面の高さ（展開したとき）
    sW = math.hypot(H, (L - a) / 2)  # 左右の斜面の高さ
    no = circled(number)
    top = [(-a / 2, -b / 2), (a / 2, -b / 2), (a / 2, b / 2), (-a / 2, b / 2)]
    front = [(-a / 2, -b / 2), (-L / 2, -b / 2 - sL), (L / 2, -b / 2 - sL), (a / 2, -b / 2)]
    back = [(-a / 2, b / 2), (a / 2, b / 2), (L / 2, b / 2 + sL), (-L / 2, b / 2 + sL)]

    def side(where):
        # 左右の斜面: 上の辺（上の面の下に貼る）と2本の斜めの辺（前後の斜面の裏に貼る）にのりしろ
        poly = [(0.0, 0.0), (b, 0.0), (b + (W - b) / 2, sW), (-(W - b) / 2, sW)]
        return poly_part(f"{no} 山の横の斜面（{where}）", [poly], fill,
                         tab_edges=[(poly[0], poly[1]), (poly[1], poly[2]), (poly[3], poly[0])],
                         label_at=(b / 2, sW * 0.6))

    center = poly_part(f"{no} 山の上と前後の斜面", [top, front, back], fill, label_at=(0.0, 0.0))
    sides = [side("左"), side("右")]
    if center.w <= max_w and center.h <= max_h:
        return [center] + sides
    # 大きいときは、上の面と前後の斜面も別々にする（前後の斜面の上の辺にのりしろ）
    top_part = poly_part(f"{no} 山の上の面", [top], fill, label_at=(0.0, 0.0))

    def slope(where, poly, inner):
        return poly_part(f"{no} 山の{where}の斜面", [poly], fill, tab_edges=[inner], label_at=_centroid(poly))

    return [top_part, slope("前", front, (front[3], front[0])), slope("後ろ", back, (back[0], back[1]))] + sides


def pyramid_roof_parts(label: str, L: float, W: float, rise: float, fill: str) -> list[Part]:
    """四角すいの屋根（宝形屋根）。三角形を頂点のまわりに並べ、一周しきらないよう必要なら2枚に分ける"""
    e = math.sqrt(rise * rise + (L / 2) ** 2 + (W / 2) ** 2)
    bases = [L, W, L, W]
    angles = [2 * math.asin(min(1.0, base / (2 * e))) for base in bases]
    groups = [[0, 1, 2, 3]] if sum(angles) <= math.radians(310) else [[0, 1], [2, 3]]
    out = []
    for gi, group in enumerate(groups):
        faces = []
        phi = -math.pi / 2 - sum(angles[i] for i in group) / 2
        apex = (0.0, 0.0)
        first = last = None
        for i in group:
            p = (e * math.cos(phi), e * math.sin(phi))
            phi += angles[i]
            q = (e * math.cos(phi), e * math.sin(phi))
            faces.append([apex, p, q])
            first = first or (apex, p)
            last = (apex, q)
        name = label if len(groups) == 1 else f"{label}（{gi + 1}/{len(groups)}）"
        out.append(poly_part(name, faces, fill, tab_edges=[last], label_at=_centroid(faces[0])))
    return out


def truss(ox, oy, W, H):
    n = max(1, round(W / max(H, 8)))
    step = W / n
    return "".join(
        f'<polyline points="{pts([(ox + i * step, oy + H), (ox + i * step + step / 2, oy), (ox + (i + 1) * step, oy + H)])}" class="print" fill="none"/>'
        for i in range(n)
    )


def windows(ox, oy, W, H, step=9, rows_every=12):
    if H < 14:
        return ""
    out = []
    for r in range(int((H - 6) // rows_every)):
        x = ox + 4
        while x + 5 <= ox + W - 3:
            out.append(f'<rect x="{f(x)}" y="{f(oy + 6 + r * rows_every)}" width="5" height="6" class="window"/>')
            x += step
    return "".join(out)


def tower_windows(ox, oy, W, H):
    """名所（塔・お寺・お城など）: 窓をまばらにし、階の区切りの線を入れる"""
    out = [windows(ox, oy, W, H, step=16, rows_every=18)]
    y = oy + 18
    while y < oy + H - 4:
        out.append(_line((ox, y - 3), (ox + W, y - 3), "print"))
        y += 18
    return "".join(out)


def arches(ox, oy, W, H):
    """高架橋の側面: アーチの下を影の色で塗る（切り抜かなくても、くぐれるように見える）"""
    n = max(1, int(W // 40))
    s = W / n
    out = []
    for i in range(n):
        r = min(s * 0.35, H * 0.4)
        cx = ox + i * s + s / 2
        out.append(
            f'<path d="M{f(cx - r)},{f(oy + H)} L{f(cx - r)},{f(oy + H - r)} A{f(r)},{f(r)} 0 0 1 {f(cx + r)},{f(oy + H - r)} L{f(cx + r)},{f(oy + H)} Z" class="shade"/>'
        )
    return "".join(out)


def waves(ox, oy, W, H):
    return "".join(
        f'<path d="M{f(ox + 3 + j * 16)},{f(oy + 6 + i * 8)} q4,-2 8,0 t8,0" class="print" fill="none"/>'
        for i in range(int(H // 8))
        for j in range(int((W - 6) // 16))
    )


def platform_top(ox, oy, W, H):
    """ホームの上面: 線路側のふちに黄色い線（点字ブロック）"""
    band = min(1.6, H / 6)
    return (f'<rect x="{f(ox)}" y="{f(oy + 1.5)}" width="{f(W)}" height="{f(band)}" class="yellow"/>'
            f'<rect x="{f(ox)}" y="{f(oy + H - 1.5 - band)}" width="{f(W)}" height="{f(band)}" class="yellow"/>')


def train_sides(L, W):
    """車両のかべの帯（横・前・横・後ろ）に、窓・ドア・前の窓を描く"""

    def draw(ox, oy, total, H):
        out = []
        x = ox
        for i, c in enumerate((L, W, L, W)):
            if i % 2 == 0:
                # 横: 窓の列と、両開きのドア
                doors = max(2, min(4, round(c / 45)))
                for d in range(doors):
                    dx = x + c * (d + 0.5) / doors - 3
                    out.append(f'<rect x="{f(dx)}" y="{f(oy + H * 0.2)}" width="6" height="{f(H * 0.72)}" class="door"/>')
                wx = x + 4
                while wx + 4 <= x + c - 4:
                    if all(abs(wx + 2 - (x + c * (d + 0.5) / doors)) > 6 for d in range(doors)):
                        out.append(f'<rect x="{f(wx)}" y="{f(oy + H * 0.22)}" width="4" height="{f(H * 0.3)}" class="window"/>')
                    wx += 6
            else:
                # 前・後ろ: 大きな窓2つとライト
                out.append(f'<rect x="{f(x + c * 0.12)}" y="{f(oy + H * 0.18)}" width="{f(c * 0.32)}" height="{f(H * 0.35)}" class="window"/>')
                out.append(f'<rect x="{f(x + c * 0.56)}" y="{f(oy + H * 0.18)}" width="{f(c * 0.32)}" height="{f(H * 0.35)}" class="window"/>')
                out.append(f'<circle cx="{f(x + c * 0.2)}" cy="{f(oy + H * 0.75)}" r="1.2" class="lamp"/>')
                out.append(f'<circle cx="{f(x + c * 0.8)}" cy="{f(oy + H * 0.75)}" r="1.2" class="lamp"/>')
            x += c
        out.append(f'<rect x="{f(ox)}" y="{f(oy + H * 0.62)}" width="{f(total)}" height="{f(min(2, H * 0.06))}" class="stripe"/>')
        return "".join(out)

    return draw


COMMON_STEPS = [
    "ふちの線（実線）にそって、はさみで切りとります。小さい子は おうちの人と いっしょに。",
    "点線に定規をあてて、折り目をつけます。色や模様のある面が外側になるように折ります。",
]


def build_parts(o: SimObject, paper: str) -> tuple[list[Part], list[str], list[str]]:
    """かんたんな形の部品と、注意、組み立ての手順（部品の番号つき）"""
    L, W, H, kind = o.length, o.width, o.height, o.kind
    fill = COLORS[kind]
    max_w, max_h = usable(paper)
    parts: list[Part] = []
    warnings: list[str] = []
    steps: list[str] = []
    count = 0

    def num() -> str:
        nonlocal count
        count += 1
        return circled(count)

    def add(label, cols, rows, tabs=None, decorate=None, bend_rows=()):
        n = num()
        parts.extend(split_grid(f"{n} {label}", cols, rows, fill, max_w, tabs, decorate, bend_rows))
        return n

    if kind == "tunnel":
        h = max(H, TUNNEL_MIN_HEIGHT)
        if h != H:
            warnings.append(f"トンネルの高さを{f(H)}mmから{f(h)}mmにしました（列車が通る高さ）")
        w = max(W, TUNNEL_MIN_WIDTH)
        if w != W:
            warnings.append(f"トンネルの幅を{f(W)}mmから{f(w)}mmにしました（線路1本が通る幅）")
        wall = h - w / 2
        arched = wall >= 6
        if arched:
            arc = math.pi * w / 2
            c = add("トンネルのかべと天井", [L], [wall, arc, wall], {"top": True, "bottom": True}, bend_rows=(1,))
            bend = f"{c}の まん中の太い所は、折らずに 丸く曲げて かまぼこの形にします（えんぴつに巻くと きれいに曲がります）。"
        else:
            c = add("トンネルのかべと天井", [L], [h, w, h], {"top": True, "bottom": True})
            bend = f"{c}を点線で折って、門のような「コ」の字の形にします。"
        p1, p2 = num(), num()
        parts += [portal_part(f"{p1} トンネルの入口（手前）", w, h, fill, arched),
                  portal_part(f"{p2} トンネルの入口（おく）", w, h, fill, arched)]
        steps += [bend,
                  f"{p1}と{p2}の まわりの のりしろを うしろに折り、{c}の両はしの内がわに 貼ります。",
                  "下の のりしろで、線路をまたぐように 台に貼ります。"]
    elif kind == "bridge":
        d = min(max(H, 8), 30)
        s1 = add("橋の横の板（左）", [L], [d], {"top": True}, truss)
        s2 = add("橋の横の板（右）", [L], [d], {"top": True}, truss)
        fl = add("橋の床（線路をのせる）", [L], [W])
        steps += [f"{s1}と{s2}の 上の のりしろを 内がわに折ります。",
                  f"{fl}の 長い2本の辺の うらに、{s1}と{s2}の のりしろを貼って、横の板を 下に立てます。",
                  f"{fl}の上に 線路をのせます。"]
    elif kind == "viaduct":
        h = max(H, 10)
        s1 = add("高架橋の横の板（左）", [L], [h], {"top": True, "bottom": True}, arches)
        s2 = add("高架橋の横の板（右）", [L], [h], {"top": True, "bottom": True}, arches)
        fl = add("高架橋の床（線路をのせる）", [L], [W])
        steps += [f"{s1}と{s2}の 上と下の のりしろを 内がわに折ります。",
                  f"{fl}の 長い辺の うらに、{s1}と{s2}の 上の のりしろを貼ります。",
                  "下の のりしろで 台に貼り、床の上に 線路をのせます。"]
    elif kind == "water":
        n = add("水面", [L], [W], None, waves)
        steps += [f"{n}を切りとって、台に 平らに貼ります。"]
    elif kind == "mountain":
        n = num()
        hill = hill_parts(count, L, W, max(H, 10), fill, max_w, max_h)
        parts += hill
        if len(hill) == 3:
            steps += [f"{n}の まん中の四角が 山のてっぺんです。前と後ろの斜面を 点線で下に折ります。",
                      f"{n}の 横の斜面（左・右）の のりしろを折り、てっぺんの左右の辺の うらと、前後の斜面の ななめの辺の うらに 貼ります。"]
        else:
            steps += [f"{n}の前後の斜面の のりしろを、てっぺんの四角の 長い辺の うらに 貼ります。",
                      f"{n}の横の斜面の のりしろを、てっぺんの短い辺の うらと、前後の斜面の ななめの辺の うらに 貼ります。"]
        steps += ["できた山を 台に置いて、まわりを のりで とめます。"]
    elif kind == "vehicle":
        body_h = max(H * 0.82, 6)
        n = add("車体（横・前・横・後ろ）", [L, W, L, W], [body_h], {"top": True, "right": True}, train_sides(L, W))
        roof = num()
        parts.extend(split_grid(f"{roof} 屋根", [L], [W * 1.12], "#9aa3ab", max_w, None, None, (0,)))
        steps += [f"{n}を点線で折って 細長い箱の形にし、右はしの のりしろで とじます。",
                  f"上の のりしろを 内がわに折ります。",
                  f"{roof}の屋根を 少し丸く曲げて、のりしろの上に のせて貼ります。"]
    else:
        # 箱形（ホーム・名所など）: 四方の壁を1本の帯にし、上面を別にする
        h = max(H, 3)
        decorate = {"platform": None, "landmark": tower_windows}.get(kind, windows)
        n = add("まわりのかべ（4面）", [L, W, L, W], [h], {"top": True, "bottom": True, "right": True}, decorate)
        if kind == "landmark" and min(L, W) >= 12:
            top = num()
            parts += pyramid_roof_parts(f"{top} とんがり屋根", L, W, min(L, W) * 0.45, "#8c6f5a")
            roof_step = f"{top}の屋根の 三角を点線で折り、はしの のりしろで とじて とんがりの形にし、かべの上に のせて貼ります。"
        else:
            top = add("上の面" if kind == "platform" else "屋根", [L], [W], None, platform_top if kind == "platform" else None)
            roof_step = f"上の のりしろを 内がわに折り、{top}を のせて貼ります。"
        steps += [f"{n}を点線で折って 四角い つつにし、右はしの のりしろで とじます。",
                  roof_step,
                  "下の のりしろを 内がわに折って、台に貼ります。"]
    for p in parts:
        if p.h > max_h or p.w > max_w:
            warnings.append(f"「{p.label}」（{f(p.w)}×{f(p.h)}mm）が用紙（{paper}）に収まりません。大きい用紙で印刷してください")
    split = sorted({p.label.split(" ")[0] for p in parts if "（1/" in p.label})
    if split:
        steps.insert(0, f"{'・'.join(split)}は いくつかに分かれています。はしの のりしろで 1本に つないでから 組み立てます。")
    return parts, warnings, COMMON_STEPS + steps


def layout(parts: list[Part], paper: str) -> list[list[tuple[Part, float, float]]]:
    """高い順に、左から右・上から下へ並べる。あふれたら次の用紙"""
    max_w, max_h = usable(paper)
    pages: list[list[tuple[Part, float, float]]] = [[]]
    x = y = row_h = 0.0
    for p in sorted(parts, key=lambda p: -p.h):
        if x > 0 and x + p.w > max_w:
            x, y, row_h = 0.0, y + row_h + GAP, 0.0
        if y > 0 and y + p.h > max_h:
            pages.append([])
            x = y = row_h = 0.0
        pages[-1].append((p, x, y))
        x += p.w + GAP
        row_h = max(row_h, p.h)
    return pages


STYLE = (
    ".cut{stroke:#222;stroke-width:0.3}"
    ".fold{stroke:#555;stroke-width:0.25;stroke-dasharray:2 1.2;fill:none}"
    ".bend{stroke:#9a8f80;stroke-width:0.15;stroke-dasharray:0.6 1.6}"
    ".tab{fill:#eeeeee}"
    ".print{stroke:#7a6f60;stroke-width:0.2}"
    ".shade{fill:#6f6a62;stroke:#5a554e;stroke-width:0.2}"
    ".window{fill:#9fb3c8}"
    ".door{fill:#8a96a3}"
    ".lamp{fill:#fff3b0;stroke:#777;stroke-width:0.15}"
    ".stripe{fill:#2f7d4f}"
    ".yellow{fill:#f2c200}"
    ".label{font-size:3px;fill:#444;font-family:sans-serif;paint-order:stroke;stroke:#fff;stroke-width:0.8px;stroke-linejoin:round}"
    ".head{font-size:4.2px;fill:#222;font-family:sans-serif;font-weight:bold}"
    ".note{font-size:2.8px;fill:#555;font-family:sans-serif}"
    ".step{font-size:3.3px;fill:#222;font-family:sans-serif}"
    ".scale{stroke:#222;stroke-width:0.3}"
)

NO_BREAK_BEFORE = "、。）」ー"


def wrap_ja(text: str, width: int) -> list[str]:
    """日本語の文を、だいたい width 文字ずつに分ける（句読点では行を始めない）"""
    lines, cur = [], ""
    for ch in text:
        if len(cur) >= width and ch not in NO_BREAK_BEFORE:
            lines.append(cur)
            cur = ""
        cur += ch
    if cur:
        lines.append(cur)
    return lines


def steps_block(steps: list[str], width: float):
    """「つくりかた」の枠。(高さ, draw(x, y)) を返す"""
    size, line_h = 3.3, 4.6
    chars = max(20, int((width - 10) / size))
    lines: list[str] = []
    for i, s in enumerate(steps, 1):
        wrapped = wrap_ja(s, chars - 2)
        lines += [f"{i}. {wrapped[0]}"] + [f"　 {w}" for w in wrapped[1:]]
    height = 11 + len(lines) * line_h

    def draw(x, y):
        out = [f'<rect x="{f(x)}" y="{f(y)}" width="{f(width)}" height="{f(height)}" rx="2" fill="#fffaf0" stroke="#d9c9a8" stroke-width="0.3"/>',
               f'<text x="{f(x + 4)}" y="{f(y + 6.5)}" class="head">つくりかた</text>']
        out += [f'<text x="{f(x + 4)}" y="{f(y + 12 + i * line_h)}" class="step">{escape(t)}</text>'
                for i, t in enumerate(lines)]
        return "".join(out)

    return height, draw


def page_svg(placed, title: str, paper: str, page_no: int, page_count: int, notice: str, extra: str = "") -> str:
    pw, ph = PAPERS[paper]
    ox, oy = MARGIN, MARGIN + HEADER
    sx = pw - MARGIN - 50
    body = "".join(part.draw(ox + x, oy + y) for part, x, y in placed)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{f(pw)}mm" height="{f(ph)}mm" viewBox="0 0 {f(pw)} {f(ph)}">'
        f"<style>{STYLE}</style>"
        f'<rect width="{f(pw)}" height="{f(ph)}" fill="#ffffff"/>'
        f'<text x="{MARGIN}" y="{MARGIN + 4}" class="head">{escape(title)}（{page_no}/{page_count}）</text>'
        f'<text x="{MARGIN}" y="{MARGIN + 9}" class="note">{escape(notice)}</text>'
        f'<text x="{MARGIN}" y="{MARGIN + 13}" class="note">実線=はさみで切る・点線=折る・灰色=のりしろ（のりを付ける所）。</text>'
        f'<text x="{MARGIN}" y="{MARGIN + 17}" class="note">拡大・縮小せず実寸（100%）で印刷し、右の目盛りが定規で50mmか確かめてください。</text>'
        f'<line x1="{f(sx)}" y1="{MARGIN + 12}" x2="{f(sx + 50)}" y2="{MARGIN + 12}" class="scale"/>'
        f'<line x1="{f(sx)}" y1="{MARGIN + 10}" x2="{f(sx)}" y2="{MARGIN + 14}" class="scale"/>'
        f'<line x1="{f(sx + 50)}" y1="{MARGIN + 10}" x2="{f(sx + 50)}" y2="{MARGIN + 14}" class="scale"/>'
        f'<text x="{f(sx + 25)}" y="{MARGIN + 8.5}" class="note" text-anchor="middle">50mm</text>'
        f"{body}{extra}</svg>"
    )


def building_spec(o: SimObject) -> ModelSpec:
    """駅舎・建物を、この Web アプリの切妻屋根の建物（実物の m 単位）に換算する。高さの約3割を屋根にする"""
    to_m = SCALE / 1000.0
    total = max(o.height, 6.0)
    wall = total * 0.7
    rise = total - wall
    half_depth = o.width / 2
    pitch = math.degrees(math.atan2(rise, half_depth))
    return ModelSpec(
        name=o.name,
        scale=SCALE,
        width_m=min(o.length * to_m, 100),
        depth_m=min(o.width * to_m, 100),
        height_m=min(wall * to_m, 50),
        overhang_m=0.3,
        pitch_deg=min(max(pitch, 10), 60),
        style="standard",
        roof="gable",
    )


GABLE_LABELS = {
    "Front wall": "正面のかべ",
    "Back wall": "うらのかべ",
    "Left wall": "左のかべ（三角）",
    "Right wall": "右のかべ（三角）",
    "Roof A": "屋根A",
    "Roof B": "屋根B",
}
GABLE_ORDER = ["Front wall", "Left wall", "Back wall", "Right wall", "Roof A", "Roof B"]


def gable_parts(o: SimObject, paper: str) -> tuple[list[Part], list[str]] | None:
    """切妻屋根の建物の部品（generator.py）と手順。どれか1つでも用紙に収まらなければ None"""
    max_w, max_h = usable(paper)
    found = {gp["name"]: gp for gp in generator.build_parts(building_spec(o))}
    if any(gp["w"] > max_w or gp["h"] > max_h for gp in found.values()):
        return None
    parts = []
    nums = {}
    for i, name in enumerate(n for n in GABLE_ORDER if n in found):
        gp = found[name]
        nums[name] = circled(i + 1)
        label = f"{nums[name]} {GABLE_LABELS[name]}"
        body = "".join(generator._svg_graphic(g) for g in gp["graphics"])

        def draw(x, y, body=body, label=label):
            return (f'<g transform="translate({f(x)},{f(y)})">{body}</g>'
                    f'<text x="{f(x + 6)}" y="{f(y + 3.5)}" class="label">{escape(label)}</text>')

        parts.append(Part(label, gp["w"], gp["h"], draw))
    walls = "・".join(nums[n] for n in GABLE_ORDER[:4])
    steps = COMMON_STEPS + [
        f"{walls}の かべを この順に、横の のりしろで つないで 四角い箱にします（三角のかべが 左右に来ます）。",
        "下の のりしろを 内がわに折って、台に貼ります。",
        f"{nums['Roof A']}の屋根Aの のりしろに、{nums['Roof B']}の屋根Bを 山の形に 貼り合わせます。",
        "三角のかべの 上の辺に のりを付けて、屋根を のせます。",
    ]
    return parts, steps


def generate(req: NetsRequest) -> dict:
    o = req.object
    title = f"{o.name}（{KIND_LABELS[o.kind]}・1/150・{f(o.length)}×{f(o.width)}×{f(o.height)}mm）"
    parts, warnings, steps = build_parts(o, req.paper)
    if o.kind in ("station", "building"):
        gable = gable_parts(o, req.paper)
        if gable:
            parts, steps = gable
            warnings = ["三角の屋根（切妻屋根）の建物として、高さの約3割を屋根にしました。窓と扉は印刷の模様です"]
        else:
            warnings.insert(0, "大きいので、屋根を平らにした箱形にしました")
    pages = layout(parts, req.paper)
    # 「つくりかた」は最後の用紙のあいた所に入れる。入らなければ1枚足す
    max_w, max_h = usable(req.paper)
    block_h, block = steps_block(steps, max_w)
    used = max((y + p.h for p, x, y in pages[-1]), default=0.0)
    top = used + GAP if used else 0.0
    if top + block_h > max_h:
        pages.append([])
        top = 0.0
    if len(pages) > MAX_PAGES:
        raise HTTPException(422, "展開図が20枚を超えます。大きさを小さくするか、大きい用紙を選んでください")
    extra = block(MARGIN, MARGIN + HEADER + top)
    labels = {p.label.split(" ")[0] for p in parts}
    return {
        "pages": [page_svg(placed, title, req.paper, i + 1, len(pages), req.notice,
                           extra if i == len(pages) - 1 else "")
                  for i, placed in enumerate(pages)],
        "warnings": warnings,
        "steps": steps,
        "parts": len(labels),
    }


def check_token(authorization: str | None) -> None:
    token = os.environ.get("PAPERCRAFT_API_TOKEN", "").strip()
    if not token:
        return
    given = (authorization or "").removeprefix("Bearer ").strip() if (authorization or "").startswith("Bearer ") else ""
    if not hmac.compare_digest(given.encode(), token.encode()):
        raise HTTPException(401, "トークンが正しくありません")


@router.post("/v1/nets")
def nets(req: NetsRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    return generate(req)


class MeshObject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    kind: Kind
    note: str = Field(default="", max_length=200)


class MeshNetsRequest(BaseModel):
    """SenroLab で置いた大きさに合わせた3Dモデル。OBJ の 1 = 模型の 1mm、Y が高さ"""
    model_config = ConfigDict(extra="forbid")

    source: Literal["senrolab"]
    scale: Literal["1/150"] = "1/150"
    paper: Literal["A4"] = "A4"
    object: MeshObject
    obj: str = Field(min_length=1, max_length=MAX_MESH_BYTES)
    mtl: str = Field(default="", max_length=256 * 1024)
    notice: str = Field(default="", max_length=300)


def _notice_items(text: str, y: float) -> list[dict]:
    """組み立て説明のページの下に、注意書きを小さく足す"""
    if not text:
        return []
    return [{"t": "text", "x": 12, "y": y + i * 4, "s": line, "size": 2.8,
             "fill": "#555555", "anchor": "start", "bold": False}
            for i, line in enumerate(mesh_guide._wrap(text, 95, 1)) if line]


def generate_mesh(req: MeshNetsRequest) -> dict:
    o = req.object
    try:
        mesh = load_mesh(req.obj.encode("utf-8"), "model.obj")
        colors = parse_mtl(req.mtl.encode("utf-8")) if req.mtl else {}
        net = unfold(mesh, unit="mm", scale=1, glue_tabs=True, materials=colors, use_colors=True)
    except MeshError as exc:
        status = 422 if exc.code in (400, 413, 415) else exc.code
        raise HTTPException(status, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    spec = ModelSpec(name=o.name, scale=SCALE, template="box",
                     width_m=0.05, depth_m=0.05, height_m=0.05, roof="flat", pitch_deg=0)
    try:
        sheets = generator.page_jobs(spec, net.parts)
    except ValueError:
        sheets = None
    if sheets is None or len(sheets) + 1 > MAX_PAGES:
        raise HTTPException(422, TOO_MANY_PAGES)
    total = len(sheets) + 1
    part_pages: dict[int, list[int]] = {}
    for index, sheet in enumerate(sheets, 2):
        for place in sheet["placements"]:
            number = int(place["part"]["name"].split()[-1])
            if index not in part_pages.setdefault(number, []):
                part_pages[number].append(index)
    guide = mesh_guide.build_page(net.guide, name=o.name, scale=SCALE, size_mm=net.stats["size_mm"],
                                  z_up=False, part_pages=part_pages, total_pages=total)
    guide += _notice_items(req.notice, 294)
    pages = [mesh_guide.to_svg(guide)]
    pages += [generator.render_svg(spec, i, parts=net.parts, page_offset=1) for i in range(len(sheets))]
    # 単位は SenroLab が mm にそろえて送るので、単位の確認を促す注意は出さない
    warnings = [w for w in net.warnings if isinstance(w, str) and not w.startswith("OBJ/STLの座標には単位")][:19]
    warnings.insert(0, "1枚目は組み立て方の説明です。2枚目からの部品を番号どおりに貼り合わせます")
    steps = COMMON_STEPS + ["1枚目の組み立て説明を見ながら、部品の番号の順に、同じ番号の辺どうしを のりしろで 貼り合わせます。"]
    return {"pages": pages, "warnings": [w[:300] for w in warnings], "steps": steps, "parts": len(net.parts)}


@router.post("/v1/mesh-nets")
def mesh_nets(req: MeshNetsRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    return generate_mesh(req)


@router.get("/health")
def health():
    return {"ok": True}
