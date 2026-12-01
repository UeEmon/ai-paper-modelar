"""自作のジェネレーターで、RTM のマンション（tests/fixtures）の展開図を作り、時間・メモリ・枚数を測る。

使い方: python scripts/compare/run_ours.py 出力フォルダ [むずかしさ,…]（例 kids,adult。メモリは1つずつ測るとよい）
"""
import gzip
import json
import os
import resource
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PAPERCRAFT_API_TOKEN", "t" * 40)
os.environ.setdefault("PAPER_MODELAR_DATA_DIR", str(Path(sys.argv[1]) / "_data"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
fx = ROOT / "tests" / "fixtures"
obj = gzip.decompress((fx / "rtm_mansion.obj.gz").read_bytes()).decode()
mtl = (fx / "rtm_mansion.mtl").read_text()
client = TestClient(app)
res = client.post("/v1/handoffs", headers={"Authorization": "Bearer " + "t" * 40}, json={
    "source": "senrolab", "notice": "比較の試験",
    "object": {"name": "41×62マンションW", "kind": "other", "length": 273.3, "width": 413.3, "height": 393.3, "note": ""},
    "obj": obj, "mtl": mtl})
res.raise_for_status()
path = res.json()["path"]
rows = []
levels = sys.argv[2].split(",") if len(sys.argv) > 2 else ["kids", "adult", "faithful"]
for level in levels:
    for paper in ("A4", "A3"):
        if level == "faithful" and paper == "A3":
            continue
        t = time.time()
        r = client.get(f"{path}/nets", params={"level": level, "paper": paper})
        sec = round(time.time() - t, 2)
        row = {"tool": "ours", "level": level, "paper": paper, "status": r.status_code, "sec": sec}
        if r.status_code == 200:
            d = r.json()
            row |= {"pages": len(d["pages"]), "warnings": d["warnings"]}
            folder = out / f"ours_{level}_{paper}"
            folder.mkdir(exist_ok=True)
            for i, svg in enumerate(d["pages"], 1):
                (folder / f"page{i:02d}.svg").write_text(svg)
        else:
            row["error"] = r.json().get("detail") or r.text[:200]
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
peak_mb = peak // (1024 * 1024) if sys.platform == "darwin" else peak // 1024
print(json.dumps({"tool": "ours", "peak_mb": peak_mb}))
(out / f"ours_{'_'.join(levels)}.json").write_text(json.dumps({"rows": rows, "peak_mb": peak_mb}, ensure_ascii=False, indent=1))
