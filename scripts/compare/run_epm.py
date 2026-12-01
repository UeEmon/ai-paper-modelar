"""Blender の Export Paper Model（GPL のアドオン。このリポジトリには入れない）で、同じマンションを展開して比べる。

使い方（bpy を入れた Python 3.11 で）:
  python scripts/compare/run_epm.py アドオンのフォルダ 出力フォルダ 入力(raw|shell) 用紙(A4|A3) 色(NONE|TEXTURE)
アドオンのフォルダは https://github.com/addam/export-paper-model-from-blender を clone した所。
shell は自作の「忠実再現」用に整えた形（三角形2,400）を使う。
"""
import gzip
import json
import os
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
addon, out, which, paper, tex = sys.argv[1:6]
out = Path(out)
work = Path(tempfile.mkdtemp())
(work / "addons").mkdir()
shutil.copytree(addon, work / "addons" / "export_paper_model", ignore=shutil.ignore_patterns(".git"))
fx = ROOT / "tests" / "fixtures"
obj = gzip.decompress((fx / "rtm_mansion.obj.gz").read_bytes()).decode()
if which == "shell":
    sys.path.insert(0, str(ROOT))
    from app.paper_shape import faithful_shell
    obj = faithful_shell(obj)
(work / "m.obj").write_text("mtllib m.mtl\n" + obj)
shutil.copy(fx / "rtm_mansion.mtl", work / "m.mtl")

import bpy  # noqa: E402  （addon_utils は bpy を読んでからでないと読めない）
import addon_utils  # noqa: E402

bpy.ops.wm.read_factory_settings(use_empty=True)
sd = bpy.context.preferences.filepaths.script_directories.new()
sd.directory = str(work)
bpy.utils.refresh_script_paths()
addon_utils.enable("export_paper_model", default_set=True)
sce = bpy.context.scene
sce.unit_settings.scale_length = 0.001  # 1 = 1mm
t = time.time()
bpy.ops.wm.obj_import(filepath=str(work / "m.obj"), forward_axis='NEGATIVE_Z', up_axis='Y')
o = bpy.context.selected_objects[0]
bpy.context.view_layer.objects.active = o
sce.paper_model.use_auto_scale = False
sce.paper_model.scale = 1
sce.paper_model.limit_by_page = True
folder = out / f"epm_{which}_{paper}_{tex}"
folder.mkdir(parents=True, exist_ok=True)
row = {"tool": "export_paper_model", "input": which, "faces": len(o.data.polygons), "paper": paper, "texture": tex}
try:
    bpy.ops.export_mesh.paper_model(filepath=str(folder / "net.svg"), file_format='SVG', page_size_preset=paper,
                                    scale=1, texture_type=tex, output_dpi=150, image_packing='ISLAND_EMBED')
    row |= {"ok": True, "pages": len(list(folder.glob("net*.svg")))}
except Exception as exc:  # noqa: BLE001
    row |= {"ok": False, "error": str(exc).splitlines()[-1][:300]}
row["sec"] = round(time.time() - t, 1)
shutil.rmtree(work, ignore_errors=True)
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
row["peak_mb"] = peak // (1024 * 1024) if sys.platform == "darwin" else peak // 1024
print(json.dumps(row, ensure_ascii=False))
with open(out / "epm.jsonl", "a") as fh:
    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
