# 展開図の比較（自作 と Blender の Export Paper Model）

RTM のマンション（`tests/fixtures/rtm_mansion.obj.gz`。SenroLab で .ngto を OBJ にしたもの。1/150・mm）で、
自作のジェネレーターと Export Paper Model の展開図・時間・メモリ・枚数を比べる。

1. 自作: `python scripts/compare/run_ours.py out`（`requirements.txt` を入れた Python で）
   - 本番と同じメモリ（512MB）で測るときは Docker で: `docker build -t papercraft . && docker run --rm -m 512m -v "$PWD:/w" -w /w papercraft python scripts/compare/run_ours.py out/docker`
2. Export Paper Model: Python 3.11 に `pip install bpy==5.0.1` と、このリポジトリの `requirements.txt` を入れ、
   アドオンを `git clone https://github.com/addam/export-paper-model-from-blender` してから
   `python scripts/compare/run_epm.py <アドオン> out raw A3 NONE` など（raw/shell × A4/A3 × NONE/TEXTURE）
   - アドオンは GPL なので、このリポジトリには入れない（比べるときに別に取ってくる）
