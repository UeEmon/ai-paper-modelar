"""「紙で作りやすい形」: 3Dモデルを「つつ（角柱）」にした展開図（paper_shape.py で形を決める）。

部品は、断面のまわりを1周する帯と、両はしのふた2枚だけ。帯の面は元のモデルの近い所の色で塗る。
"""
from __future__ import annotations

import math

from fastapi import HTTPException

from . import paper_shape
from .mesh_unfolder import MeshError, parse_mtl
from .senrolab import (
    COMMON_STEPS, GAP, HEADER, KIND_LABELS, MARGIN, MAX_PAGES, TAB, Part, circled, f, layout,
    page_svg, poly_part, split_grid, steps_block, usable,
)

DEFAULT_FILL = "#e3ddd2"


def _lighten(hex_color: str) -> str:
    """真っ黒・真っ白に近い色は、印刷して線や番号が見えるくらいに寄せる"""
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, TypeError):
        return DEFAULT_FILL
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum < 60:
        r, g, b = (int(c + (90 - c) * 0.6) for c in (r, g, b))
    if lum > 245:
        r, g, b = (int(c * 0.93) for c in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


LEVEL_LABELS = {"kids": "子供向け", "adult": "大人向け"}


def prism_nets(name: str, kind: str, obj: str, mtl: str, paper: str, notice: str, detail: str = "kids") -> dict:
    try:
        prism = paper_shape.build_prism(obj, along_length=kind == "vehicle", detail=detail)
        colors = parse_mtl(mtl.encode("utf-8")) if mtl else {}
    except MeshError as exc:
        raise HTTPException(422, str(exc)) from exc

    def color(material: str) -> str:
        c = colors.get(material)
        return _lighten(c) if c else DEFAULT_FILL

    max_w, max_h = usable(paper)
    poly = prism.polygon
    n = len(poly)
    cols = [math.dist(poly[i], poly[(i + 1) % n]) for i in range(n)]
    fills = [color(m) for m in prism.side_materials]
    length = prism.length

    def paint(ox, oy, W, H):
        out, x = [], ox
        for c, fill in zip(cols, fills):
            out.append(f'<rect x="{f(x)}" y="{f(oy)}" width="{f(c)}" height="{f(H)}" fill="{fill}"/>')
            x += c
        return "".join(out)

    band, cap_a, cap_b = circled(1), circled(2), circled(3)
    parts: list[Part] = []
    pieces = max(1, math.ceil(length / (max_h - 2 * TAB - 2)))
    for j in range(pieces):
        tabs = {"top": j == 0, "bottom": True, "right": True}
        label = f"{band} まわりの帯" + (f"（{j + 1}/{pieces}）" if pieces > 1 else "")
        parts += split_grid(label, cols, [length / pieces], DEFAULT_FILL, max_w, tabs, paint)
    # 帯の上のはし（①の1番目）から見て反時計回り。SVG は y が下向きなので、上のふたは v を反転して描く
    top_end = 1 if prism.axis == 2 else 0
    top_poly = [(u, -v) for u, v in poly]
    bottom_poly = [(u, v) for u, v in poly]
    parts.append(poly_part(f"{cap_a} ふたA", [top_poly], color(prism.cap_materials[top_end])))
    parts.append(poly_part(f"{cap_b} ふたB", [bottom_poly], color(prism.cap_materials[1 - top_end])))

    split = sorted({p.label.split(" ")[0] for p in parts if "（1/" in p.label})
    steps = list(COMMON_STEPS)
    if split or pieces > 1:
        steps.append(f"{band}は いくつかに分かれています。横は右はしの のりしろで、たては下の のりしろを "
                     "となりの部品の ふちの うらに貼って、1つの帯に つなぎます。")
    steps += [
        f"{band}を点線で折って、{cap_a}・{cap_b}と同じ形の つつにし、右はしの のりしろで とじます。",
        f"上と下の のりしろを 内がわに折り、帯の上がわに{cap_a}、下がわに{cap_b}を 貼って ふたをします。",
        "細かい出っぱり（手すり・アンテナ・車輪など）は省いています。紙や つまようじで 足しても楽しいです。",
    ]
    warnings = ["3Dモデルを、紙で組み立てやすい「つつ」の形にしました。細かい所は省いています"]
    if prism.fill_ratio < 0.6:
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
    if len(pages) > MAX_PAGES:
        raise HTTPException(422, "展開図が20枚を超えます。大きさを小さくしてください")
    extra = block(MARGIN, MARGIN + HEADER + top)
    title = f"{name}（{KIND_LABELS.get(kind, 'その他')}・{LEVEL_LABELS[detail]}・1/150・長さ{f(length)}mm）"
    return {
        "pages": [page_svg(placed, title, paper, i + 1, len(pages), notice, extra if i == len(pages) - 1 else "")
                  for i, placed in enumerate(pages)],
        "warnings": warnings,
        "steps": steps,
        "parts": 3,
    }
