"""「紙で作りやすい形」: 3Dモデルを「つつ（角柱）」にした展開図（paper_shape.py で形を決める）。

部品は、断面のまわりを1周する帯と、両はしのふた2枚だけ。帯の面は元のモデルの近い所の色で塗る。
"""
from __future__ import annotations

import base64
import io
import itertools
import math

import numpy as np
from PIL import Image

from fastapi import HTTPException

from . import paper_shape
from .mesh_unfolder import MeshError, parse_mtl
from .senrolab import (
    COMMON_STEPS, GAP, HEADER, KIND_LABELS, MARGIN, TAB, Part, circled, f, grid_part, layout,
    page_svg, poly_part, steps_block, usable,
)

DEFAULT_FILL = "#e3ddd2"
# 「つつ」は部品が単純なので、大きな建物でも作れるように、ほかの形（20枚）より多くまで許す
MAX_PRISM_PAGES = 30


def _lighten(hex_color: str) -> str:
    """真っ黒・真っ白に近い色は、印刷して線や番号が見えるくらいに寄せる"""
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, TypeError):
        return DEFAULT_FILL
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum < 100:
        # 暗い色は、折り線（点線）と番号が見えるくらいに明るくする
        r, g, b = (int(c + (150 - c) * 0.6) for c in (r, g, b))
    if lum > 245:
        r, g, b = (int(c * 0.93) for c in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


LEVEL_LABELS = {"kids": "子供向け", "adult": "大人向け"}


def _clip(poly, x0, y0, x1, y1):
    """多角形を長方形で切り取る（Sutherland–Hodgman）"""
    def cut(pts, inside, cross):
        out = []
        for i, a in enumerate(pts):
            b = pts[(i + 1) % len(pts)]
            if inside(a):
                out.append(a)
                if not inside(b):
                    out.append(cross(a, b))
            elif inside(b):
                out.append(cross(a, b))
        return out

    def at_x(x):
        return lambda a, b: (x, a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0]))

    def at_y(y):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]), y)

    pts = list(poly)
    for inside, cross in ((lambda p: p[0] >= x0, at_x(x0)), (lambda p: p[0] <= x1, at_x(x1)),
                          (lambda p: p[1] >= y0, at_y(y0)), (lambda p: p[1] <= y1, at_y(y1))):
        if len(pts) < 3:
            return []
        pts = cut(pts, inside, cross)
    out = []
    for q in pts:
        if not out or math.dist(out[-1], q) > 0.05:
            out.append(q)
    if len(out) > 1 and math.dist(out[0], out[-1]) <= 0.05:
        out.pop()
    return out if len(out) >= 3 and abs(_area(out)) > 1.0 else []


def _area(poly):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1])) / 2


def _cut_columns(cols: list[float], n: int) -> list[list[float]]:
    """帯（面の幅の並び）を、同じ幅の n 枚に切る。切れ目は面の途中でもよい（平らな所を のりしろで つなぐ）"""
    step = sum(cols) / n
    groups: list[list[float]] = [[] for _ in range(n)]
    k, room = 0, step
    for c in cols:
        while c > 1e-6:
            take = min(c, room)
            groups[k].append(take)
            c -= take
            room -= take
            if room <= 1e-6 and k < n - 1:
                k, room = k + 1, step
    return [[c for c in g if c > 1e-6] for g in groups]


def band_parts(label: str, cols: list[float], length: float, max_w: float, max_h: float, paint) -> list[Part]:
    """まわりの帯。用紙の幅いっぱいの枚数に切り、たても1枚に2段以上のるように段の数を選ぶ"""
    perimeter = sum(cols)
    n = max(1, math.ceil(perimeter / (max_w - TAB - 1)))
    rows_min = max(1, math.ceil(length / (max_h - 2 * TAB - 2)))

    def pages(rows: int) -> float:
        h = length / rows + 2 * TAB
        return rows * n / max(1, int((max_h + GAP) // (h + GAP)))

    rows = min(range(rows_min, rows_min + 4), key=lambda r: (math.ceil(pages(r)), r))
    groups = _cut_columns(cols, n)
    height = length / rows
    out = []
    for j in range(rows):
        off = 0.0
        for i, g in enumerate(groups):
            def deco(ox, oy, w, h, off=off, j=j):
                return (f'<svg x="{f(ox)}" y="{f(oy)}" width="{f(w)}" height="{f(h)}" '
                        f'viewBox="{f(off)} {f(j * height)} {f(w)} {f(h)}" overflow="hidden">'
                        f'{paint(off, j * height, w, h)}</svg>')
            name = label
            if rows > 1 and n > 1:
                name += f"（{j + 1}段目・{i + 1}/{n}）"
            elif rows > 1:
                name += f"（{j + 1}/{rows}）"
            elif n > 1:
                name += f"（{i + 1}/{n}）"
            out.append(grid_part(name, g, [height], DEFAULT_FILL, {"top": j == 0, "bottom": True, "right": True}, deco))
            off += sum(g)
    return out


def _grid_pieces(poly, nx, ny):
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    cw, ch = (x1 - x0) / nx, (y1 - y0) / ny
    pieces = []
    for j in range(ny):
        for i in range(nx):
            cx0, cy0 = x0 + i * cw, y0 + j * ch
            cx1, cy1 = cx0 + cw, cy0 + ch
            piece = _clip(poly, cx0, cy0, cx1, cy1)
            if not piece:
                continue
            tabs = []
            for a, b in zip(piece, piece[1:] + piece[:1]):
                if (i < nx - 1 and abs(a[0] - cx1) < 0.01 and abs(b[0] - cx1) < 0.01) or \
                        (j < ny - 1 and abs(a[1] - cy1) < 0.01 and abs(b[1] - cy1) < 0.01):
                    if math.dist(a, b) > 1.0:
                        tabs.append((a, b))
            pieces.append((piece, tabs))
    return pieces, cw, ch


def cap_parts(label: str, poly, fill: str, max_w: float, max_h: float, picture=None) -> list[Part]:
    """ふた。用紙に入らないときは升目に切って、右と下の切り口に のりしろを付ける（となりの部品の うらに貼る）。
    向き（そのまま・90度回す）と分け方は、用紙の枚数がいちばん少なくなるものを選ぶ。
    picture(dx, dy, piece, rot) は面の模様（rot=1 なら 90度回した部品）"""
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    if max(xs) - min(xs) <= max_w - 2 and max(ys) - min(ys) <= max_h - 2:
        deco = (lambda dx, dy: picture(dx, dy, poly, 0)) if picture else None
        return [poly_part(label, [poly], fill, decorate=deco)]
    best = None
    for rot in (0, 1):
        shape = poly if rot == 0 else [(-y, x) for x, y in poly]
        sx = max(p[0] for p in shape) - min(p[0] for p in shape)
        sy = max(p[1] for p in shape) - min(p[1] for p in shape)
        nx0 = max(1, math.ceil(sx / (max_w - TAB - 2)))
        ny0 = max(1, math.ceil(sy / (max_h - TAB - 2)))
        for nx in range(nx0, nx0 + 3):
            for ny in range(ny0, ny0 + 3):
                pw, ph = sx / nx + TAB + 2, sy / ny + TAB + 2
                per = max(1, int((max_w + GAP) // (pw + GAP))) * max(1, int((max_h + GAP) // (ph + GAP)))
                key = (math.ceil(nx * ny / per) + (nx * ny) / 1000, nx * ny)
                if best is None or key < best[0]:
                    best = (key, rot, shape, nx, ny)
    _, rot, shape, nx, ny = best
    pieces, _, _ = _grid_pieces(shape, nx, ny)

    def part(name, piece, tabs=()):
        deco = (lambda dx, dy: picture(dx, dy, piece, rot)) if picture else None
        return poly_part(name, [piece], fill, tab_edges=tabs, decorate=deco)

    if len(pieces) == 1:
        return [part(label, pieces[0][0])]
    return [part(f"{label}（{k + 1}/{len(pieces)}）", piece, tabs) for k, (piece, tabs) in enumerate(pieces)]


_clip_ids = itertools.count(1)


def _png(img: np.ndarray, palette: list[tuple[int, int, int]]) -> str:
    """番号の絵を、色の表を付けた PNG（data URL）にする"""
    pic = Image.fromarray(img.astype(np.uint8), "P")
    pic.putpalette([c for rgb in palette for c in rgb])
    buf = io.BytesIO()
    pic.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _image(img: np.ndarray, palette, x: float, y: float, pixel: float) -> str:
    h, w = img.shape
    if not h or not w:
        return ""
    return (f'<image x="{f(x)}" y="{f(y)}" width="{f(w * pixel)}" height="{f(h * pixel)}" preserveAspectRatio="none" '
            f'image-rendering="pixelated" style="image-rendering:pixelated" href="{_png(img, palette)}"/>')


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)


BLOCK_NAMES = {1: [""], 2: ["下の段", "上の段"], 3: ["下の段", "まん中の段", "上の段"]}


def _block_parts(prism, numbers, block, color, max_w, max_h, marks=(), bottom=True):
    """1段（1本のつつ）の部品: まわりの帯と、ふた2枚。marks は上のふたに かく、上の段を貼る位置 [(多角形, 文字)]"""
    band_no, cap_a, cap_b = numbers
    poly = prism.polygon
    n = len(poly)
    cols = [math.dist(poly[i], poly[(i + 1) % n]) for i in range(n)]
    fills = [color(m) for m in prism.side_materials]
    length = prism.length
    pattern = prism.pattern if prism.pattern is not None and len(prism.pattern.names) < 255 else None
    if pattern is not None:
        palette = [_rgb(color(m)) for m in pattern.names] + [_rgb(DEFAULT_FILL)]
        px = pattern.pixel

        def indexed(img):
            return np.where(img < 0, len(pattern.names), img)

        def paint(x0, y0, w, h):
            """帯の (x0, y0) から幅 w・高さ h の所の模様（帯の座標）"""
            c0, r0 = max(0, int(x0 / px)), max(0, int(y0 / px))
            c1, r1 = int(math.ceil((x0 + w) / px)), int(math.ceil((y0 + h) / px))
            return _image(indexed(pattern.band[r0:r1, c0:c1]), palette, c0 * px, r0 * px, px)
    else:
        def paint(x0, y0, w, h):
            out, x = [], 0.0
            for c, fill in zip(cols, fills):
                if x + c > x0 and x < x0 + w:
                    out.append(f'<rect x="{f(x)}" y="{f(y0)}" width="{f(c)}" height="{f(h)}" fill="{fill}"/>')
                x += c
            return "".join(out)

    def cap_deco(img, flip, cap_marks=()):
        """ふたの模様と、上の段を貼る位置の点線（部品の形で切り取る）"""
        if pattern is None and not cap_marks:
            return None

        def draw(dx, dy, piece, rot=0):
            dx0, dy0 = dx, dy
            dx = dy = 0.0  # 模様は元の向きで描き、あとで 90度回す（rot=1）
            inner = ""
            if pattern is not None:
                u0, v1 = pattern.cap_origin
                h = img.shape[0] * px
                y = (v1 - h) if flip else -v1
                inner += _image(indexed(img[::-1] if flip else img), palette, u0 + dx, y + dy, px)
            for mark, text in cap_marks:
                pts = " ".join(f"{f(x + dx)},{f(y_ + dy)}" for x, y_ in mark)
                cx = sum(x for x, _ in mark) / len(mark) + dx
                cy = sum(y_ for _, y_ in mark) / len(mark) + dy
                inner += (f'<polygon points="{pts}" fill="#ffffff" fill-opacity="0.35" stroke="#d04a02" '
                          f'stroke-width="0.6" stroke-dasharray="2 1.2"/>'
                          f'<text x="{f(cx)}" y="{f(cy)}" class="label" text-anchor="middle" '
                          f'style="font-size:4px;fill:#d04a02">{text}</text>')
            cid = f"cap{next(_clip_ids)}"
            pts = " ".join(f"{f(x + dx0)},{f(y_ + dy0)}" for x, y_ in piece)
            turn = " matrix(0 1 -1 0 0 0)" if rot else ""
            return (f'<clipPath id="{cid}"><polygon points="{pts}"/></clipPath><g clip-path="url(#{cid})">'
                    f'<g transform="translate({f(dx0)} {f(dy0)}){turn}">{inner}</g></g>')
        return draw

    prefix = f"{block}の" if block else ""
    parts = band_parts(f"{band_no} {prefix}まわりの帯", cols, length, max_w, max_h, paint)
    # 帯の上のはし（①の1番目）から見て反時計回り。SVG は y が下向きなので、上のふたは v を反転して描く
    top_end = 1 if prism.top_hi else 0
    top_poly = [(u, -v) for u, v in poly]
    bottom_poly = [(u, v) for u, v in poly]
    top_marks = [([(u, -v) for u, v in mp], text) for mp, text in marks]
    parts += cap_parts(f"{cap_a} {prefix}ふたA（上）" if block else f"{cap_a} ふたA", top_poly,
                       color(prism.cap_materials[top_end]), max_w, max_h,
                       cap_deco(pattern.caps[top_end] if pattern else None, False, top_marks))
    if bottom:
        parts += cap_parts(f"{cap_b} {prefix}ふたB（下）" if block else f"{cap_b} ふたB", bottom_poly,
                           color(prism.cap_materials[1 - top_end]), max_w, max_h,
                           # 下を向いたふた（建物の床）は見えないので、模様を印刷しない
                           None if prism.axis == 1 else cap_deco(pattern.caps[1 - top_end] if pattern else None, True))
    return parts


def prism_nets(name: str, kind: str, obj: str, mtl: str, paper: str, notice: str, detail: str = "kids") -> dict:
    try:
        prisms = paper_shape.build_shape(obj, along_length=kind == "vehicle", detail=detail, pattern=True)
        colors = parse_mtl(mtl.encode("utf-8")) if mtl else {}
    except MeshError as exc:
        raise HTTPException(422, str(exc)) from exc

    def color(material: str) -> str:
        c = colors.get(material)
        return _lighten(c) if c else DEFAULT_FILL

    max_w, max_h = usable(paper)
    count = len(prisms)
    names = BLOCK_NAMES.get(count) or [f"{k + 1}段目" for k in range(count)]
    # 上の段は、下の段のふたの上に のりしろで直接貼るので、下のふたは作らない（見えない所の紙を減らす）
    numbers, no = [], 0
    for k in range(count):
        need = 3 if k == 0 else 2
        numbers.append(tuple(circled(no + i + 1) for i in range(need)) + (("",) if need == 2 else ()))
        no += need
    parts: list[Part] = []
    for k, prism in enumerate(prisms):
        marks = []
        if k + 1 < count:
            up = prisms[k + 1]
            marks = [(up.polygon, f"ここに{numbers[k + 1][0]}の{names[k + 1]}")]
        parts += _block_parts(prism, numbers[k], names[k], color, max_w, max_h, marks, bottom=k == 0)

    split = sorted({p.label.split(" ")[0] for p in parts if "（" in p.label.split(" ", 1)[1].replace("（上）", "").replace("（下）", "")})
    steps = list(COMMON_STEPS)
    if split:
        steps.append(f"{'・'.join(split)}は いくつかに分かれています。右と下の のりしろを となりの部品の "
                     "ふちの うらに貼って、1つに つなぎます（番号のあとの（2/4）や（1段目・3/8）が、何段目の何枚目かです）。")
    for k, (band_no, cap_a, cap_b) in enumerate(numbers):
        head = f"{names[k]}: " if count > 1 else ""
        if cap_b:
            steps += [
                f"{head}{band_no}を点線で折って、{cap_a}・{cap_b}と同じ形の つつにし、右はしの のりしろで とじます。",
                f"上と下の のりしろを 内がわに折り、帯の上がわに{cap_a}、下がわに{cap_b}を 貼って ふたをします。",
            ]
        else:
            steps += [
                f"{head}{band_no}を点線で折って、{cap_a}と同じ形の つつにし、右はしの のりしろで とじます。"
                f"上の のりしろを 内がわに折って{cap_a}を貼り、下の のりしろは 外がわに折ります。",
                f"{names[k]}の下の のりしろに のりを付けて、{names[k - 1]}のふた{numbers[k - 1][1]}に かいてある"
                "点線の わくに合わせて貼ります。",
            ]
    steps.append("細かい出っぱり（手すり・アンテナ・車輪など）は省いています。紙や つまようじで 足しても楽しいです。")
    warnings = ["3Dモデルを、紙で組み立てやすい「つつ」の形にしました。細かい所は省いています"]
    if count > 1:
        warnings.append(f"高さで形が変わるので、{count}つの段に分けました。下の段から作って、上に重ねます")
    if prisms[0].fill_ratio < 0.55:
        warnings.append("元の形とはだいぶ違います。「忠実再現」も試してください")
    for p in parts:
        if p.w > max_w or p.h > max_h:
            warnings.append(f"「{p.label}」が用紙（{paper}）に収まりません。大きい用紙で印刷してください")

    pages = layout(parts, paper)
    block_h, block = steps_block(steps, max_w)
    used = max((y + p.h for p, x, y in pages[-1]), default=0.0)
    top = used + GAP if used else 0.0
    if top + block_h > max_h:
        pages.append([])
        top = 0.0
    if len(pages) > MAX_PRISM_PAGES:
        raise HTTPException(422, f"展開図が{MAX_PRISM_PAGES}枚を超えます。大きい用紙（A3）を選ぶか、置く大きさを小さくしてください")
    if len(pages) > 10:
        hint = "A3 で印刷すると枚数が減ります" if paper == "A4" else "時間をかけて ゆっくり作りましょう"
        warnings.append(f"大きな物なので、展開図が{len(pages)}枚になりました。{hint}")
    extra = block(MARGIN, MARGIN + HEADER + top)
    size = (f"高さ{f(sum(p.length for p in prisms))}mm" if count > 1 else f"長さ{f(prisms[0].length)}mm")
    title = f"{name}（{KIND_LABELS.get(kind, 'その他')}・{LEVEL_LABELS[detail]}・1/150・{size}）"
    return {
        "pages": [page_svg(placed, title, paper, i + 1, len(pages), notice, extra if i == len(pages) - 1 else "")
                  for i, placed in enumerate(pages)],
        "warnings": warnings,
        "steps": steps,
        "parts": sum(3 if k == 0 else 2 for k in range(count)),
    }
