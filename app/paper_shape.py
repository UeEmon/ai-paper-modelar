"""細かすぎる・閉じていない3Dモデル（RealTrainMod の車両や設置物など）を、紙で組み立てやすい形にする。

RTM のモデルは、たくさんの小さな部品が重なっていたり、面が閉じていなかったりするので、
そのままでは展開図にできない（部品が何百にもなり、つながらない）。そこで「つつ（角柱）」にする:

1. 三角形を細かい点にして、立方体の升目（ボクセル）に塗り、中身の詰まった形にする（すき間や窓の穴はふさぐ）
2. 長さ・幅・高さの3つの向きのうち、その向きに押し出した「つつ」がいちばん元の形に近い向きを選ぶ
   （電車なら長さの向き＝横から見た断面、切妻屋根の家なら棟の向き＝五角形の断面）
3. その向きから見た影（シルエット）の外形を、少ない角の多角形にする
4. 多角形のまわりの帯（折ってつつにする）と、両はしのふた2枚にする。帯の面ごとに、元のモデルの近い面の色を塗る

部品は3つ（帯が長ければ分ける）で、親子でも組み立てられる。細かい出っぱりは省く。
numpy だけを使う（サーバーのメモリ 512MB の中で動くように、升目の数を抑える）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .mesh_unfolder import MeshError

#: 受け付ける大きさ（SenroLab から 1MB 以内の OBJ が来る）
MAX_INPUT_FACES = 200_000
MAX_INPUT_VERTICES = 200_000
#: 升目の数（いちばん長い辺を何個に分けるか）
DEFAULT_RESOLUTION = 40
MAX_CELLS = 120_000
#: 展開に回す三角形の数の目安（紙で組み立てられるくらい）
TARGET_FACES = 600


@dataclass
class PaperShape:
    obj: str
    mtl: str
    faces: int
    resolution: int


def parse_obj_text(text: str) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """OBJ を読む（多角形は扇形に三角形へ、usemtl を面ごとに覚える）。テクスチャ座標・法線は使わない"""
    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    mats: list[str] = []
    current = ""
    for raw in text.splitlines():
        parts = raw.split()
        if not parts:
            continue
        head = parts[0]
        if head == "v" and len(parts) >= 4:
            try:
                x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
            except ValueError as exc:
                raise MeshError("3Dモデルの座標値が不正です。") from exc
            if not all(np.isfinite((x, y, z))) or max(abs(x), abs(y), abs(z)) > 1e7:
                raise MeshError("NaN・無限大・極端な座標は使用できません。")
            vertices.append((x, y, z))
            if len(vertices) > MAX_INPUT_VERTICES:
                raise MeshError("3Dモデルが大きすぎます（頂点200,000まで）。", 413)
        elif head == "f" and len(parts) >= 4:
            ids = []
            for token in parts[1:]:
                try:
                    i = int(token.split("/")[0])
                except ValueError as exc:
                    raise MeshError("3Dモデルの面のデータが不正です。") from exc
                i = i - 1 if i > 0 else len(vertices) + i
                if not 0 <= i < len(vertices):
                    raise MeshError("3Dモデルの面が、ない頂点を指しています。")
                ids.append(i)
            for k in range(1, len(ids) - 1):
                faces.append((ids[0], ids[k], ids[k + 1]))
                mats.append(current)
            if len(faces) > MAX_INPUT_FACES:
                raise MeshError("3Dモデルが大きすぎます（三角形200,000まで）。", 413)
        elif head == "usemtl":
            current = parts[1] if len(parts) > 1 else ""
    if not vertices or not faces:
        raise MeshError("頂点または三角形のデータがありません。")
    return np.asarray(vertices, dtype=np.float64), np.asarray(faces, dtype=np.int64), mats


def _surface_cells(tri: np.ndarray, origin: np.ndarray, pitch: float, shape: tuple[int, int, int],
                   labels: np.ndarray | None = None, label_grid: np.ndarray | None = None) -> np.ndarray:
    """三角形（T×3×3）の上に点を細かく打ち、当たった升目に印を付ける。
    labels（三角形ごとの番号）があれば、label_grid の升目にその番号を書く"""
    grid = np.zeros(shape, dtype=bool)
    edges = np.stack([np.linalg.norm(tri[:, 1] - tri[:, 0], axis=1),
                      np.linalg.norm(tri[:, 2] - tri[:, 1], axis=1),
                      np.linalg.norm(tri[:, 0] - tri[:, 2], axis=1)], axis=1).max(axis=1)
    steps = np.clip(np.ceil(edges / (pitch * 0.5)).astype(np.int64), 1, 200)
    for k in np.unique(steps):
        sel = tri[steps == k]
        sel_labels = labels[steps == k] if labels is not None else None
        i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        keep = (i + j) <= k
        a, b = i[keep] / k, j[keep] / k
        w = np.stack([1 - a - b, a, b], axis=1)  # P×3
        chunk = max(1, 2_000_000 // max(1, len(w)))
        for s in range(0, len(sel), chunk):
            p = np.einsum("pk,tkd->tpd", w, sel[s:s + chunk]).reshape(-1, 3)
            idx = np.floor((p - origin) / pitch).astype(np.int64)
            idx = np.clip(idx, 0, np.asarray(shape) - 1)
            grid[idx[:, 0], idx[:, 1], idx[:, 2]] = True
            if sel_labels is not None:
                lab = np.repeat(sel_labels[s:s + chunk], len(w))
                label_grid[idx[:, 0], idx[:, 1], idx[:, 2]] = lab
    return grid


def _neighbors6(grid: np.ndarray) -> list[np.ndarray]:
    out = []
    for axis in range(3):
        for d in (1, -1):
            g = np.roll(grid, d, axis=axis)
            sl = [slice(None)] * 3
            sl[axis] = 0 if d == 1 else -1
            g[tuple(sl)] = False
            out.append(g)
    return out


def _dilate(grid: np.ndarray) -> np.ndarray:
    out = grid.copy()
    for g in _neighbors6(grid):
        out |= g
    return out


def _erode(grid: np.ndarray) -> np.ndarray:
    out = grid.copy()
    for g in _neighbors6(grid):
        out &= g
    return out


def _outside(occupied: np.ndarray) -> np.ndarray:
    """升目の外側（ふちから、ふさがれていない所をたどって行ける所）"""
    free = ~occupied
    reach = np.zeros_like(occupied)
    reach[0, :, :] = reach[-1, :, :] = True
    reach[:, 0, :] = reach[:, -1, :] = True
    reach[:, :, 0] = reach[:, :, -1] = True
    reach &= free
    while True:
        grown = _dilate(reach) & free
        if grown.sum() == reach.sum():
            return grown
        reach = grown




AXES = ("x", "y", "z")


def cell_pitch(size: np.ndarray, resolution: int) -> float:
    """升目の大きさ(mm)。薄い物でも2升以上の厚みにし、升目の数は抑える"""
    longest = float(size.max())
    if longest < 1:
        raise MeshError("3Dモデルが小さすぎます。")
    pitch = min(longest / resolution, max(float(size.min()), longest / 200) / 2)
    while np.prod(np.ceil(size / pitch) + 4) > MAX_CELLS:
        pitch *= 1.15
    return pitch


def solid_cells(verts: np.ndarray, faces: np.ndarray, resolution: int = DEFAULT_RESOLUTION,
                labels: np.ndarray | None = None):
    """中身の詰まった升目。labels があれば (詰まった升目, 表面の升目の中心(mm), その番号) を返す"""
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    size = hi - lo
    pitch = cell_pitch(size, resolution)
    origin = lo - 2 * pitch
    shape = tuple(int(n) for n in np.ceil(size / pitch) + 4)
    label_grid = np.full(shape, -1, dtype=np.int64)
    occupied = _surface_cells(verts[faces], origin, pitch, shape, labels, label_grid)
    solid = ~_outside(_dilate(occupied))
    eroded = _erode(solid)
    if eroded.any() and eroded.sum() >= solid.sum() * 0.5:
        solid = eroded | (solid & occupied)
    if labels is None:
        return solid
    cells = np.argwhere(occupied)
    return solid, origin + (cells + 0.5) * pitch, label_grid[cells[:, 0], cells[:, 1], cells[:, 2]]


def best_axis(solid: np.ndarray) -> int:
    """押し出した「つつ」が、元の詰まった形にいちばん近い向き（0=x, 1=y, 2=z）"""
    total = solid.sum()
    best, score = 0, -1.0
    for axis in range(3):
        shadow = solid.any(axis=axis)
        present = solid.any(axis=tuple(a for a in range(3) if a != axis))
        prism = shadow.sum() * present.sum()
        ratio = total / prism if prism else 0.0
        # 上下に押し出す（屋根が平らになる）より、横に押し出す方を少し優先する
        if axis == 1:
            ratio *= 0.97
        if ratio > score:
            best, score = axis, ratio
    return best


def _shadow_mask(verts2: np.ndarray, faces: np.ndarray, cells: int = 160):
    """2次元に写した三角形の影（升目）。外形の内側の穴はふさぐ"""
    lo, hi = verts2.min(axis=0), verts2.max(axis=0)
    size = hi - lo
    pitch = max(float(size.max()) / cells, 1e-6)
    origin = lo - 2 * pitch
    shape = tuple(int(n) for n in np.ceil(size / pitch) + 5)
    tri = np.concatenate([verts2[faces], np.zeros((len(faces), 3, 1))], axis=2)
    o3 = np.array([origin[0], origin[1], -0.5])
    mask = _surface_cells(tri, o3, pitch, (shape[0], shape[1], 1))[:, :, 0]
    # 細い すき間をふさいでから、外側をたどって中の穴を埋める
    m3 = mask[:, :, None]
    m3 = _dilate(np.pad(m3, ((0, 0), (0, 0), (1, 1))))[:, :, 1:2]
    filled = ~_outside(np.pad(m3, ((0, 0), (0, 0), (1, 1))))[:, :, 1:2]
    filled = filled[:, :, 0]
    shrunk = _erode(np.pad(filled[:, :, None], ((0, 0), (0, 0), (1, 1)), constant_values=True))[:, :, 1]
    if shrunk.sum() >= filled.sum() * 0.6:
        filled = shrunk | mask
    return filled, origin, pitch


def _largest_loop(mask: np.ndarray) -> list[tuple[int, int]]:
    """升目の境目をたどって、いちばん大きい外形の輪（角の点の並び、反時計回り）"""
    m = np.pad(mask, 1)
    nxt: dict[tuple[int, int], list[tuple[int, int]]] = {}
    # 中の升目を左に見て進む向きの辺を集める
    for i, j in np.argwhere(m):
        if not m[i, j - 1]:
            nxt.setdefault((i + 1, j), []).append((i, j))       # 下の辺: 右から左
        if not m[i, j + 1]:
            nxt.setdefault((i, j + 1), []).append((i + 1, j + 1))  # 上の辺: 左から右
        if not m[i - 1, j]:
            nxt.setdefault((i, j), []).append((i, j + 1))       # 左の辺: 下から上
        if not m[i + 1, j]:
            nxt.setdefault((i + 1, j + 1), []).append((i + 1, j))  # 右の辺: 上から下
    loops = []
    while nxt:
        start = next(iter(nxt))
        loop = [start]
        cur = start
        while True:
            outs = nxt.get(cur)
            if not outs:
                break
            nx_ = outs.pop()
            if not outs:
                del nxt[cur]
            if nx_ == start:
                break
            loop.append(nx_)
            cur = nx_
        if len(loop) >= 4:
            loops.append(loop)
    if not loops:
        raise MeshError("3Dモデルの外形を取り出せませんでした。")

    def area(loop):
        a = np.asarray(loop, dtype=float)
        return 0.5 * float(np.sum(a[:, 0] * np.roll(a[:, 1], -1) - np.roll(a[:, 0], -1) * a[:, 1]))

    best = max(loops, key=lambda lp: abs(area(lp)))
    if area(best) < 0:
        best = best[::-1]
    return [(i - 1, j - 1) for i, j in best]


def _dp(points: np.ndarray, tol: float) -> list[int]:
    """Douglas-Peucker（開いた折れ線）。残す点の番号"""
    keep = [0, len(points) - 1]
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        p, q = points[a], points[b]
        d = q - p
        n = float(np.hypot(*d))
        seg = points[a + 1:b]
        if n < 1e-12:
            dist = np.hypot(*(seg - p).T)
        else:
            dist = np.abs(d[0] * (seg[:, 1] - p[1]) - d[1] * (seg[:, 0] - p[0])) / n
        k = int(dist.argmax())
        if dist[k] > tol:
            keep.append(a + 1 + k)
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return sorted(set(keep))


def _segments_cross(a, b, c, d) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def _simple(poly: list[tuple[float, float]]) -> bool:
    n = len(poly)
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if _segments_cross(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                return False
    return True


def _area(poly) -> float:
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                     for i in range(len(poly)))


def _drop_short_edges(poly: list[tuple[float, float]], min_len: float) -> list[tuple[float, float]]:
    """紙で折れないほど短い辺（細い面）をなくす。面積がいちばん変わらない方の角を消す"""
    poly = list(poly)
    while len(poly) > 3:
        n = len(poly)
        lengths = [np.hypot(poly[(i + 1) % n][0] - poly[i][0], poly[(i + 1) % n][1] - poly[i][1]) for i in range(n)]
        i = int(np.argmin(lengths))
        if lengths[i] >= min_len:
            break
        base = _area(poly)
        options = [poly[:k] + poly[k + 1:] for k in (i, (i + 1) % n)]
        poly = min(options, key=lambda q: abs(_area(q) - base))
    return poly


#: 難しさごとの外形の細かさ（角の数の上限・まとめる誤差・いちばん短い辺）
DETAIL = {
    "kids": {"max_corners": 8, "tol": 0.04, "min_edge": (5.0, 0.08)},
    "adult": {"max_corners": 20, "tol": 0.012, "min_edge": (2.5, 0.03)},
}


def _snap_square(poly: list[tuple[float, float]], deg: float = 6.0) -> list[tuple[float, float]]:
    """ほとんど縦・横の辺（deg 度以内）を、ぴったり縦・横にする（ブロックの建物の外形は直角が多い）"""
    pts = [list(p) for p in poly]
    lim = math.tan(math.radians(deg))
    for _ in range(3):
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            if abs(dx) > 1e-9 and abs(dy) <= abs(dx) * lim:
                a[1] = b[1] = (a[1] + b[1]) / 2
            elif abs(dy) > 1e-9 and abs(dx) <= abs(dy) * lim:
                a[0] = b[0] = (a[0] + b[0]) / 2
    return [(float(x), float(y)) for x, y in pts]


def outline_polygon(points: np.ndarray, size: float, detail: str = "adult") -> list[tuple[float, float]]:
    """升目の階段の外形を、少ない角の多角形にする（反時計回り）"""
    d = DETAIL[detail]
    max_corners = d["max_corners"]
    min_edge = max(d["min_edge"][0], size * d["min_edge"][1])
    far = int(np.argmax(np.hypot(*(points - points[0]).T)))
    ring = np.concatenate([points, points[:1]])
    tol = max(size * d["tol"], 0.5)
    for _ in range(30):
        first = _dp(ring[:far + 1], tol)
        second = [far + k for k in _dp(ring[far:], tol)]
        idx = sorted(set(first + second) - {len(points)})
        poly = [tuple(map(float, points[i])) for i in idx]
        # ほぼ一直線の角は消す
        clean = []
        for i, p in enumerate(poly):
            a, b = poly[i - 1], poly[(i + 1) % len(poly)]
            cross = (p[0] - a[0]) * (b[1] - p[1]) - (p[1] - a[1]) * (b[0] - p[0])
            if abs(cross) > 1e-6 * size * size:
                clean.append(p)
        clean = _drop_short_edges(clean, min_edge)
        if 3 <= len(clean) <= max_corners and _simple(clean):
            snapped = _snap_square(clean)
            return snapped if _simple(snapped) and abs(_area(snapped)) > abs(_area(clean)) * 0.9 else clean
        tol *= 1.3
    lo, hi = points.min(axis=0), points.max(axis=0)
    return [(lo[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]), (lo[0], hi[1])]


@dataclass
class Prism:
    axis: int                      # 押し出す向き（0=x 長さ, 1=y 高さ, 2=z 幅）
    polygon: list[tuple[float, float]]  # 断面（mm、反時計回り）。軸の次の2つの向き (u, v)
    length: float                  # 押し出す長さ(mm)
    side_materials: list[str]      # 帯の面ごとのマテリアル名
    cap_materials: tuple[str, str]
    fill_ratio: float              # 元の形の体積 ÷ つつの体積（形の近さの目安）
    pattern: "Pattern | None" = None  # 面に印刷する模様（外から見た元のモデルの色）
    lo: float = 0.0                # 押し出す向きの始まり(mm)。段に分けたときの位置
    top_hi: bool = True            # 帯の上のはしが、押し出す向きの大きい方か


@dataclass
class Pattern:
    """外から見た元のモデルの色を、升目（1つ pixel mm）の絵にしたもの。値は names の番号"""
    names: list[str]
    pixel: float
    band: np.ndarray               # 帯（行 = 上のはしから、列 = 帯の左はしから）
    caps: tuple[np.ndarray, np.ndarray]  # はし (lo, hi) から見たふた（行 = v の大きい方から、列 = u の小さい方から）
    cap_origin: tuple[float, float]      # ふたの絵の左上の (u, v の最大)


#: 模様のために表面に打つ点の数の上限（メモリを抑える）
PATTERN_POINTS = 600_000
#: 模様の升目の数の上限（帯）
PATTERN_PIXELS = 300_000


def _surface_points(tri: np.ndarray, labels: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """三角形の上に、面積に合わせて count 個の点を打つ（毎回同じ点になるように、乱数の種は決めておく）"""
    areas = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
    rng = np.random.default_rng(0)
    pick = rng.choice(len(tri), size=count, p=areas / areas.sum())
    a, b = rng.random(count), rng.random(count)
    flip = a + b > 1
    a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
    t = tri[pick]
    pts = t[:, 0] + a[:, None] * (t[:, 1] - t[:, 0]) + b[:, None] * (t[:, 2] - t[:, 0])
    return pts, labels[pick]


def _zbuffer(col: np.ndarray, row: np.ndarray, depth: np.ndarray, lab: np.ndarray, w: int, h: int) -> np.ndarray:
    """升目ごとに、いちばん手前（depth が大きい）の点の番号。点がない升目は -1"""
    img = np.full(h * w, -1, dtype=np.int64)
    ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
    pix = row[ok] * w + col[ok]
    order = np.lexsort((depth[ok], pix))
    pix, labs = pix[order], lab[ok][order]
    last = np.r_[pix[1:] != pix[:-1], True]
    img[pix[last]] = labs[last]
    img = img.reshape(h, w)
    # 1升だけ違う色の点（重なった面のちらつき）は、まわりに合わせる
    if h > 2 and w > 2:
        mid = img[1:-1, 1:-1]
        lr, ud = img[1:-1, :-2], img[:-2, 1:-1]
        lone_x = (lr == img[1:-1, 2:]) & (lr != mid) & (lr >= 0)
        lone_y = (ud == img[2:, 1:-1]) & (ud != mid) & (ud >= 0)
        mid[lone_x] = lr[lone_x]
        mid[lone_y & ~lone_x] = ud[lone_y & ~lone_x]
    # 点のすき間（1〜2升）は、となりの色で埋める
    for _ in range(2):
        empty = img < 0
        if not empty.any():
            break
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            src = np.roll(np.roll(img, dy, axis=0), dx, axis=1)
            fill = empty & (src >= 0)
            img[fill] = src[fill]
            empty &= ~fill
    return img


def _pattern(verts, faces, face_label, names, axis, u_ax, v_ax, poly, lo, hi, top_hi, side, caps,
             clip: tuple[float, float] | None = None) -> Pattern:
    tri = verts[faces]
    area = float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum() / 2)
    perimeter = sum(float(np.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(poly, poly[1:] + poly[:1]))
    length = hi - lo
    us, vs = [p[0] for p in poly], [p[1] for p in poly]
    u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
    pixel = max(0.5, (perimeter * length / PATTERN_PIXELS) ** 0.5, ((u1 - u0) * (v1 - v0) / PATTERN_PIXELS) ** 0.5)
    # 見える升目に2〜3個は点が当たるくらい（点の数には上限がある）
    pixel = max(pixel, (area / PATTERN_POINTS * 2.5) ** 0.5)
    count = int(min(PATTERN_POINTS, max(20_000, area / pixel ** 2 * 3)))
    pts, labs = _surface_points(tri, face_label, count)
    if clip:
        keep = (pts[:, axis] >= clip[0]) & (pts[:, axis] <= clip[1])
        pts, labs = pts[keep], labs[keep]
    u, v, w = pts[:, u_ax], pts[:, v_ax], pts[:, axis]
    t = (hi - w) if top_hi else (w - lo)
    bw, bh = max(1, int(np.ceil(perimeter / pixel))), max(1, int(np.ceil(length / pixel)))
    cols, rows, depths, picked = [], [], [], []
    off = 0.0
    for a, b in zip(poly, poly[1:] + poly[:1]):
        ex, ey = b[0] - a[0], b[1] - a[1]
        L = float(np.hypot(ex, ey))
        if L <= 0:
            continue
        s = ((u - a[0]) * ex + (v - a[1]) * ey) / L
        d = ((u - a[0]) * ey - (v - a[1]) * ex) / L  # 外向き（反時計回りの多角形の右手）
        m = (s >= 0) & (s < L)
        cols.append(np.floor((off + s[m]) / pixel).astype(np.int64))
        rows.append(np.floor(t[m] / pixel).astype(np.int64))
        depths.append(d[m])
        picked.append(labs[m])
        off += L
    band = _zbuffer(np.concatenate(cols), np.concatenate(rows), np.concatenate(depths), np.concatenate(picked), bw, bh)
    # 点が当たらなかった所は、その面の色
    off = 0.0
    for (a, b), mat in zip(zip(poly, poly[1:] + poly[:1]), side):
        L = float(np.hypot(b[0] - a[0], b[1] - a[1]))
        c0, c1 = int(off / pixel), int(np.ceil((off + L) / pixel))
        block = band[:, c0:c1]
        block[block < 0] = names.index(mat) if mat in names else -1
        off += L
    cw, ch = max(1, int(np.ceil((u1 - u0) / pixel))), max(1, int(np.ceil((v1 - v0) / pixel)))
    cc = np.floor((u - u0) / pixel).astype(np.int64)
    cr = np.floor((v1 - v) / pixel).astype(np.int64)
    ends = []
    for depth, mat in ((-w, caps[0]), (w, caps[1])):
        img = _zbuffer(cc, cr, depth, labs, cw, ch)
        img[img < 0] = names.index(mat) if mat in names else -1
        ends.append(img)
    return Pattern(names, pixel, band, (ends[0], ends[1]), (u0, v1))


#: 断面の向き (u, v)。(u, v, 押し出す向き) が右手系なら上のはし（大きい方）から見て反時計回り
UV_AXES = {0: (2, 1), 1: (2, 0), 2: (0, 1)}
#: 帯の上のはしが、押し出す向きの大きい方か（x だけ小さい方。(z, y, x) は左手系なので）
TOP_HI = {0: False, 1: True, 2: True}


@dataclass
class _Model:
    verts: np.ndarray
    faces: np.ndarray
    face_label: np.ndarray
    names: list[str]
    solid: np.ndarray
    surf_points: np.ndarray
    surf_labels: np.ndarray
    origin: np.ndarray
    pitch: float


def _load(obj_text: str) -> _Model:
    verts, faces, mats = parse_obj_text(obj_text)
    names = sorted(set(mats))
    face_label = np.asarray([names.index(m) for m in mats], dtype=np.int64)
    solid, surf_points, surf_labels = solid_cells(verts, faces, labels=face_label)
    lo = verts.min(axis=0)
    pitch = cell_pitch(verts.max(axis=0) - lo, DEFAULT_RESOLUTION)
    return _Model(verts, faces, face_label, names, solid, surf_points, surf_labels, lo - 2 * pitch, pitch)


def _make_prism(m: _Model, axis: int, detail: str, span: tuple[float, float] | None = None,
                pattern: bool = False) -> Prism:
    """axis の向きに押し出した「つつ」。span があれば、その範囲（押し出す向きの mm）だけを1段として作る"""
    verts, faces = m.verts, m.faces
    u_ax, v_ax = UV_AXES[axis]
    full = (float(verts[:, axis].min()), float(verts[:, axis].max()))
    lo, hi = span or full
    faces_in = faces
    if span:
        # 外形はこの段の中の面だけから（境目の面は上の段のふた・下の段の床なので、下の段に入れる）
        eps = m.pitch * 0.5
        c = verts[faces][:, :, axis].mean(axis=1)
        inside = (c > lo + eps if lo > full[0] + 1e-6 else c >= lo - eps) & (c <= hi + eps)
        faces_in = faces[inside]
        if not len(faces_in):
            faces_in = faces
    verts2 = verts[:, [u_ax, v_ax]]
    mask, origin, pitch = _shadow_mask(verts2, faces_in)
    loop = np.asarray(_largest_loop(mask), dtype=float) * pitch + origin
    size = float(np.ptp(verts2, axis=0).max())
    poly = outline_polygon(loop, size, detail)
    length = hi - lo

    # 色: 帯の面ごとに、その面の上の何か所かで いちばん近い表面の升目のマテリアル
    def nearest(points3: np.ndarray) -> str:
        d = ((points3[:, None, :] - m.surf_points[None, :, :]) ** 2).sum(axis=2)
        picks = [m.names[i] for i in m.surf_labels[d.argmin(axis=1)] if i >= 0]
        return max(set(picks), key=picks.count) if picks else ""

    def at(u, v, w):
        p = np.zeros(3)
        p[u_ax], p[v_ax], p[axis] = u, v, w
        return p

    side = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        samples = [at(a[0] + (b[0] - a[0]) * s, a[1] + (b[1] - a[1]) * s, lo + length * t)
                   for s in (0.25, 0.5, 0.75) for t in (0.2, 0.4, 0.6, 0.8)]
        side.append(nearest(np.asarray(samples)))
    cu = sum(p[0] for p in poly) / len(poly)
    cv = sum(p[1] for p in poly) / len(poly)
    caps = tuple(nearest(np.asarray([at(cu + (p[0] - cu) * 0.5, cv + (p[1] - cv) * 0.5, w) for p in poly]))
                 for w in (lo, hi))
    pat = None
    if pattern:
        keep = faces
        if span:
            # この段の高さの所の面だけを見る（上の段の壁が、下の段の模様に写らないように）
            eps = m.pitch * 0.5
            ys = verts[faces][:, :, axis]
            keep = faces[(ys.max(axis=1) >= lo - eps) & (ys.min(axis=1) <= hi + eps)]
            labels = m.face_label[(ys.max(axis=1) >= lo - eps) & (ys.min(axis=1) <= hi + eps)]
        else:
            labels = m.face_label
        pat = _pattern(verts, keep, labels, m.names, axis, u_ax, v_ax, poly, lo, hi, TOP_HI[axis], side, caps,
                       clip=(lo - m.pitch * 0.5, hi + m.pitch * 0.5) if span else None)
    return Prism(axis, poly, length, side, caps, 1.0, pat, lo, TOP_HI[axis])


def _inside(points: np.ndarray, poly) -> np.ndarray:
    """点（N×2）が多角形の中か（偶奇判定）"""
    x, y = points[:, 0], points[:, 1]
    out = np.zeros(len(points), dtype=bool)
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if y1 == y2:
            continue
        cross = ((y1 > y) != (y2 > y)) & (x < x1 + (y - y1) * (x2 - x1) / (y2 - y1))
        out ^= cross
    return out


def _occupancy(m: _Model, prisms: list[Prism]) -> np.ndarray:
    """つつ（何段でも）が埋める升目"""
    shape = m.solid.shape
    idx = np.indices(shape).reshape(3, -1).T
    centers = m.origin + (idx + 0.5) * m.pitch
    occ = np.zeros(len(idx), dtype=bool)
    for p in prisms:
        u_ax, v_ax = UV_AXES[p.axis]
        w = centers[:, p.axis]
        band = (w >= p.lo) & (w <= p.lo + p.length)
        sel = np.nonzero(band)[0]
        occ[sel[_inside(centers[sel][:, [u_ax, v_ax]], p.polygon)]] = True
    return occ.reshape(shape)


def _iou(m: _Model, prisms: list[Prism]) -> float:
    occ = _occupancy(m, prisms)
    union = (occ | m.solid).sum()
    return float((occ & m.solid).sum()) / float(union) if union else 0.0


def _layers(m: _Model, max_blocks: int) -> list[tuple[float, float]]:
    """高さ（y）で、横の形が大きく変わる所で分けた段（下から）。段の数は max_blocks まで"""
    solid = m.solid
    ks = [k for k in range(solid.shape[1]) if solid[:, k, :].any()]
    if not ks:
        return []
    groups: list[list[int]] = [[ks[0]]]
    for k in ks[1:]:
        prev = solid[:, groups[-1][-1], :]
        cur = solid[:, k, :]
        inter, union = (prev & cur).sum(), (prev | cur).sum()
        if union and inter / union < 0.75:
            groups.append([k])
        else:
            groups[-1].append(k)
    vol = [int(solid[:, g, :].sum()) for g in groups]

    def similar(a, b):
        ma, mb = solid[:, a, :].any(axis=1), solid[:, b, :].any(axis=1)
        u = (ma | mb).sum()
        return (ma & mb).sum() / u if u else 1.0

    # 小さい段（体積 4% 未満）と、多すぎる段は、となりと似ている方へまとめる
    while len(groups) > 1:
        total = sum(vol)
        small = [i for i, v in enumerate(vol) if v < total * 0.04]
        if len(groups) <= max_blocks and not small:
            break
        if small:
            i = min(small, key=lambda i: vol[i])
            cands = [j for j in (i - 1, i + 1) if 0 <= j < len(groups)]
            j = max(cands, key=lambda j: similar(groups[i], groups[j]))
        else:
            i = max(range(len(groups) - 1), key=lambda i: similar(groups[i], groups[i + 1]))
            j = i + 1
        a, b = sorted((i, j))
        groups[a] = groups[a] + groups[b]
        vol[a] += vol[b]
        del groups[b], vol[b]
    y0, y1 = float(m.verts[:, 1].min()), float(m.verts[:, 1].max())
    spans = []
    for g in groups:
        lo = max(y0, m.origin[1] + min(g) * m.pitch)
        hi = min(y1, m.origin[1] + (max(g) + 1) * m.pitch)
        spans.append((lo, hi))
    # となりどうしをすき間なくつなぐ
    for i in range(len(spans) - 1):
        mid = (spans[i][1] + spans[i + 1][0]) / 2
        spans[i], spans[i + 1] = (spans[i][0], mid), (mid, spans[i + 1][1])
    spans[0], spans[-1] = (y0, spans[0][1]), (spans[-1][0], y1)
    return spans


#: むずかしさごとの、段の数の上限と、段を1つ増やすのに要る一致度の伸び
MAX_BLOCKS = {"kids": 2, "adult": 3}
BLOCK_GAIN = 0.03


def build_shape(obj_text: str, along_length: bool = False, detail: str = "adult",
                pattern: bool = False) -> list[Prism]:
    """紙で作る「つつ」の組（下の段から）。1本のつつと、高さで分けた段の、元の形に近い方を選ぶ。
    車両（along_length）はいつも、長さの向きの1本"""
    m = _load(obj_text)
    if along_length:
        span = m.verts.max(axis=0) - m.verts.min(axis=0)
        single = _make_prism(m, 0 if span[0] >= span[2] else 2, detail, pattern=pattern)
        single.fill_ratio = _iou(m, [single])
        return [single]
    # 大人向けは、角の多い外形が かえって元の形から離れることがあるので、少ない角の外形とも比べる
    details = [detail, "kids"] if detail != "kids" else ["kids"]
    axis = best_axis(m.solid)
    best, score, used = None, -1.0, detail
    for d in details:
        single = _make_prism(m, axis, d)
        s = _iou(m, [single])
        if s > score + 0.005:
            best, score, used = [single], s, d
    spans = _layers(m, MAX_BLOCKS.get(detail, 2))
    if len(spans) > 1:
        for d in details:
            blocks = [_make_prism(m, 1, d, span) for span in spans]
            s = _iou(m, blocks)
            if s > score + BLOCK_GAIN * (len(blocks) - len(best)) + 0.005:
                best, score, used = blocks, s, d
    if pattern:
        best = [_make_prism(m, p.axis, used, (p.lo, p.lo + p.length) if len(best) > 1 else None, pattern=True)
                for p in best]
    for p in best:
        p.fill_ratio = score
    return best


def build_prism(obj_text: str, along_length: bool = False, detail: str = "adult", pattern: bool = False) -> Prism:
    """1本の「つつ」。along_length: 車両のように、いちばん長い横の向きに押し出す（断面＝前から見た形）"""
    m = _load(obj_text)
    if along_length:
        span = m.verts.max(axis=0) - m.verts.min(axis=0)
        axis = 0 if span[0] >= span[2] else 2
    else:
        axis = best_axis(m.solid)
    p = _make_prism(m, axis, detail, pattern=pattern)
    present = m.solid.any(axis=tuple(a for a in range(3) if a != axis)).sum()
    p.fill_ratio = float(m.solid.sum()) / float(max(1, m.solid.any(axis=axis).sum() * present))
    return p


# ---- 忠実再現: 閉じていないモデルでも、升目で外側の殻を作り、平らな所をまとめて展開できる形にする ----

def _fix_edge_contacts(solid: np.ndarray) -> np.ndarray:
    """辺だけで接する升目（紙では1本の辺に4枚の面が集まって作れない）を、間を埋めてつなぐ。
    升目のふちは空けてあるので、roll で反対側から回り込んでも誤りにならない"""
    solid = solid.copy()
    for _ in range(20):
        changed = False
        for a, b in ((0, 1), (0, 2), (1, 2)):
            for sb in (1, -1):
                # p と、a 方向に1・b 方向に sb ずれた q が詰まっていて、間の2つが空いている
                q = np.roll(np.roll(solid, -1, axis=a), -sb, axis=b)
                bad = solid & q & ~np.roll(solid, -1, axis=a) & ~np.roll(solid, -sb, axis=b)
                if bad.any():
                    solid |= np.roll(bad, 1, axis=a)  # p の a 方向のとなりを埋める
                    changed = True
        if not changed:
            break
    return solid


QUADS = {
    (1, 0, 0): [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)],
    (-1, 0, 0): [(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)],
    (0, 1, 0): [(0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)],
    (0, -1, 0): [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)],
    (0, 0, 1): [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)],
    (0, 0, -1): [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)],
}


def _voxel_surface(solid: np.ndarray, origin: np.ndarray, pitch: float) -> tuple[np.ndarray, np.ndarray]:
    """詰まった升目の表面を、外向きの三角形にする（同じ角は同じ頂点）"""
    corner: dict[tuple[int, int, int], int] = {}
    verts: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []

    def vid(key):
        v = corner.get(key)
        if v is None:
            v = corner[key] = len(verts)
            verts.append(origin + pitch * np.asarray(key, dtype=np.float64))
        return v

    padded = np.pad(solid, 1)
    cells = np.argwhere(solid)
    for d, corners in QUADS.items():
        nb = padded[cells[:, 0] + 1 + d[0], cells[:, 1] + 1 + d[1], cells[:, 2] + 1 + d[2]]
        for i, j, k in cells[~nb]:
            ids = [vid((int(i) + c[0], int(j) + c[1], int(k) + c[2])) for c in corners]
            faces += [(ids[0], ids[1], ids[2]), (ids[0], ids[2], ids[3])]
    return np.asarray(verts, dtype=np.float64), np.asarray(faces, dtype=np.int64)


def is_closed_manifold(faces: np.ndarray) -> bool:
    if len(faces) < 4:
        return False
    if np.any(faces[:, 0] == faces[:, 1]) or np.any(faces[:, 1] == faces[:, 2]) or np.any(faces[:, 0] == faces[:, 2]):
        return False
    e = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    _, counts = np.unique(e, axis=0, return_counts=True)
    return bool(np.all(counts == 2))


def _decimate(verts: np.ndarray, faces: np.ndarray, target: int) -> tuple[np.ndarray, np.ndarray] | None:
    """平らな所をまとめて三角形を減らす。閉じた形を保てなければ None"""
    if len(faces) <= target:
        return verts, faces
    try:
        import trimesh

        mesh = trimesh.Trimesh(verts, faces, process=True)
        for count in (target, int(target * 0.8), int(target * 0.6)):
            small = mesh.simplify_quadric_decimation(face_count=count)
            small.remove_unreferenced_vertices()
            f = np.asarray(small.faces, dtype=np.int64)
            if len(f) <= target and is_closed_manifold(f) and small.is_winding_consistent and small.volume > 0:
                return np.asarray(small.vertices, dtype=np.float64), f
    except Exception:  # noqa: BLE001 - 減らせなければ、升目を粗くしてやり直す
        return None
    return None


def faithful_shell(obj_text: str, max_faces: int = 2400) -> str:
    """細かい・閉じていないモデルを、外側の殻（閉じた三角形 max_faces 以下）の OBJ にする。色は元のマテリアル名"""
    verts, faces, mats = parse_obj_text(obj_text)
    names = sorted(set(mats))
    face_label = np.asarray([names.index(m) for m in mats], dtype=np.int64)
    lo = verts.min(axis=0)
    size = verts.max(axis=0) - lo
    for resolution in (56, 40, 28, 20):
        solid, surf_points, surf_labels = solid_cells(verts, faces, resolution, labels=face_label)
        pitch = cell_pitch(size, resolution)
        solid = _fix_edge_contacts(solid)
        if not solid.any():
            break
        sv, sf = _voxel_surface(solid, lo - 2 * pitch, pitch)
        small = _decimate(sv, sf, max_faces)
        if small is None:
            continue
        sv, sf = small
        centers = sv[sf].mean(axis=1)
        picked: list[str] = []
        # いちばん近い表面の升目（距離の表が大きくなりすぎないように、少しずつ。サーバーのメモリは 512MB）
        sq = (surf_points ** 2).sum(axis=1)
        chunk = max(1, 4_000_000 // max(1, len(surf_points)))
        for s0 in range(0, len(centers), chunk):
            c = centers[s0:s0 + chunk]
            d = sq[None, :] - 2.0 * (c @ surf_points.T)
            picked += [names[i] if i >= 0 else "" for i in surf_labels[d.argmin(axis=1)]]
        lines = ["# SenroLab faithful shell: 1 = 1mm, Y up"]
        lines += [f"v {x:.3f} {y:.3f} {z:.3f}" for x, y, z in sv]
        current = None
        for (a, b, c), name in zip(sf, picked):
            if name != current:
                lines.append(f"usemtl {name or 'default'}")
                current = name
            lines.append(f"f {a + 1} {b + 1} {c + 1}")
        return "\n".join(lines) + "\n"
    raise MeshError("形が細かすぎて、忠実再現の展開図を作れませんでした。「大人向け」を試してください。")
