# SenroLab 連携: 展開図API の仕様

SenroLab（Nゲージのレイアウト設計アプリ、リポジトリ UeEmon/Nine-Gage-Systems）は、
「再現してみた」で作った**仮オブジェクト**（トンネル・鉄橋・駅舎・名所など、実在の製品にない物）を、
このジェネレーターに送って**ペーパークラフトの展開図**にしてもらう。
ai-paper-modelar は、この仕様のAPIを持つコンテナとして作れば SenroLab からそのまま使える。

機械が読める仕様は [openapi.yaml](openapi.yaml)。SenroLab 側の実装は
`src/lib/server/papercraft.ts`（UeEmon/Nine-Gage-Systems）。

## 手渡し（2026-12-01から。いまの SenroLab はこちらを使う）

ジェネレーターは SenroLab とは別のシステムとして `https://papercraft.<ドメイン>` で公開し、
SenroLab は「紙で作る」で利用者をこちらのページに渡す。SenroLab 自身は展開図を作らない。

1. 利用者が SenroLab の仮オブジェクトの「紙で作る」を押す（ログインが必要）
2. SenroLab のブラウザが、3Dモデルがあれば置いた大きさ（mm、Y が高さ）の OBJ を作る
3. SenroLab のサーバーが内部ネットワークで `POST {PAPERCRAFT_URL}/v1/handoffs` を呼ぶ（トークン必須）。
   本文は `/v1/nets` の `source`・`scale`・`object`・`notice` に、任意の `obj`（1MBまで）・`mtl` を足したもの。
   応答 `201 { "id", "path": "/s/<id>", "expires_at" }`
4. SenroLab が `{PAPERCRAFT_PUBLIC_URL}/s/<id>` を新しいタブで開く
5. ページ（`app/static/senrolab.html`）が `GET /s/<id>/data` と `GET /s/<id>/nets?level=kids|adult|faithful&paper=A4|A3` を呼び、
   展開図を並べて印刷する。展開図は id・むずかしさ・用紙ごとに1回だけ作って覚える。むずかしさは3段階
   （3Dモデルがないときは、どれでも種類と寸法から作る「かんたんな形」＝ `/v1/nets` と同じ）:
   - `kids`（子供向け。既定）: 3Dモデルを升目にして中身を詰め、いちばん元の形に近い向きに押し出した
     「つつ（角柱）」にする（`app/paper_shape.py`・`app/prism_nets.py`）。部品は、まわりの帯とふた2枚の3つで、
     断面は角8つまで。帯とふたには、元のモデルを外から見た模様（窓など）を印刷する（面に点を打ち、いちばん手前の色を升目の絵にした PNG。升目は約1.6〜4mm）。車両（`kind: vehicle`）は長さの向きに押し出す
     用紙に入らない大きな物（RTM のマンションなど）は、帯を用紙の幅いっぱいの枚数・段に、ふたを升目に分けて
     （右と下にのりしろ）、30枚まで作る（ほかは20枚まで）。10枚を超えると、A3 を勧める注意を出す
   - `adult`（大人向け）: 同じ「つつ」で、断面の角を20まで残す
   - `faithful`（忠実再現。A4だけ）: 閉じた三角形3,000以下のモデルは `/v1/mesh-nets` と同じくそのまま展開する。
     閉じていない・細かいモデルは、升目で外側の殻（閉じた三角形2,400以下）を作ってから展開する。
     20枚を超えるときは 422 で「大人向け」「子供向け」か、小さくすることを勧める
   - RTM の車両・設置物（.ngto も）のように、細かい・重なった・閉じていないモデルでも作れる（三角形200,000まで、OBJ 1MBまで）
   - 前の版の `shape=easy|model|simple` も受け付ける（easy=adult、model=faithful）
   - 応答には `steps`（つくりかた）と `parts`（部品の数。ページで「むずかしさ」の目安に使う）も入る

- id は推測できない乱数（`secrets.token_urlsafe(18)`）。預かった物はメモリだけに置き、24時間か、200件を超えたら古い順に消える。
- 公開するのは `/s/` と `/health` だけ。`/v1/` とジェネレーター本体の画面は内部ネットワークだけ。

## 全体の流れ（内部API。`/v1/nets` を直接呼ぶ場合）

1. 利用者が SenroLab の画面で、仮オブジェクトの「展開図」を押す
2. SenroLab のサーバーが `POST {PAPERCRAFT_URL}/v1/nets` を呼ぶ（ブラウザからは呼ばない）
3. ジェネレーターが実寸の展開図を SVG（用紙1枚ずつ）で返す
4. SenroLab が SVG を `<img>` で並べた印刷用の画面を開き、利用者が 100%（実寸）で印刷する

## エンドポイント

### `POST /v1/nets`

要求:

| 項目 | 型 | 内容 |
| --- | --- | --- |
| `source` | `"senrolab"` | 呼び出し元 |
| `scale` | `"1/150"` | 縮尺。寸法はすでにこの縮尺の実寸 |
| `paper` | `"A4"` か `"A3"` | 用紙（縦置き）。いまの SenroLab は A4 だけ送る |
| `object.name` | 文字列（1〜60） | 名前。展開図の見出しに使う |
| `object.kind` | 下の表 | 種類 |
| `object.length` | 数（1〜2000） | 線路に沿った方向の長さ(mm) |
| `object.width` | 数（1〜800） | 線路と直角の方向の幅(mm) |
| `object.height` | 数（0〜400） | 高さ(mm) |
| `object.note` | 文字列（0〜200） | 実物のどんな特徴を表したか |
| `notice` | 文字列 | 展開図に印刷してほしい注意書き |

`kind` と、作ってほしい展開図の目安:

| kind | 物 | 展開図の目安 |
| --- | --- | --- |
| `tunnel` | トンネル | 線路をまたぐ覆い（側壁＋天井の帯）と、アーチ形の穴のある坑口2枚。列車が通る内側の高さ（約30mm以上）を確保 |
| `bridge` | 鉄橋 | 側面のけた2枚（トラス模様）と床 |
| `viaduct` | 高架橋 | 側面2枚（アーチ模様）と床。height は地面から線路面まで |
| `station` | 駅舎 | 箱形（4面の壁の帯＋屋根） |
| `platform` | ホーム | 低い箱形（4面＋上面） |
| `building` | 建物 | 箱形 |
| `landmark` | 名所（塔・寺社・城など） | 箱形を基本に。形を工夫してもよい |
| `mountain` | 山・丘 | 四角錐台など |
| `water` | 川・海・湖 | 平らな板 |
| `vehicle` | 車両 | 窓とドアを印刷した車体の帯と、丸い屋根 |
| `other` | その他 | 箱形 |

応答（200）:

```json
{ "pages": ["<svg …>…</svg>"], "warnings": ["…"] }
```

- `pages`: 用紙1枚ごとの SVG（1〜20枚。`/s/<id>/nets` の子供向け・大人向けは30枚まで）。`<svg` で始まる（`<?xml …?>` は前に付けてよい）。1枚 2,000,000 文字まで。
  - **実寸**: A4 なら `width="210mm" height="297mm" viewBox="0 0 210 297"` のように mm で指定し、1 = 1mm で描く。
  - SenroLab は `<img>` で表示するので、**SVG の中で完結**させる（スクリプト・外部の画像やフォントは読み込まれない）。日本語の文字は利用者の環境のフォントで表示される。
  - 用紙に収まらない長い部品は、のりしろを付けて分けるか、`warnings` で大きい用紙を勧める。
- `warnings`: 任意。利用者に見せる注意（日本語、20件・1件300文字まで）。

エラー: 4xx/5xx と `{ "error": "利用者に見せるメッセージ（日本語）" }`。
4xx は SenroLab の画面にそのまま出す。5xx・タイムアウト（既定30秒）・形の違う応答は「作れませんでした」になる。

### `POST /v1/mesh-nets`

仮オブジェクトに3Dモデル（STL・glb・OBJ）が付いているときは、箱形で近似せず**その形のまま**展開する。
SenroLab がブラウザで、画面に置いた大きさ（`length`×`height`×`width` mm）に合わせた OBJ
（1 = 模型の 1mm、Y が高さ）を作って送るので、ジェネレーターは単位や縮尺を変えない。

| 項目 | 型 | 内容 |
| --- | --- | --- |
| `source` | `"senrolab"` | 呼び出し元 |
| `scale` | `"1/150"` | 縮尺（OBJ はすでにこの縮尺の mm） |
| `paper` | `"A4"` | いまは A4 だけ |
| `object.name` / `kind` / `note` | | `/v1/nets` と同じ |
| `obj` | 文字列（5MB まで） | OBJ のテキスト。三角形 3,000 まで |
| `mtl` | 文字列（任意） | 色（Kd）だけ使う |
| `notice` | 文字列 | 1枚目の下に印刷する注意書き |

応答は `/v1/nets` と同じ形。1枚目が組み立て説明（完成図・部品番号・順番）、2枚目からが部品。
形が複雑すぎる・閉じていないなどで作れないときは 422 と `{ "error": "…" }`。

### `GET /health`

動いていれば 200。中身は問わない。

## 展開図に入れてほしいもの

- 見出し: 名前・種類・ページ番号
- `notice` の注意書き（実在の製品・鉄道会社の公式なものではない旨）
- 「実線=切る・点線=折る・のりしろ」の凡例と、実寸の確認用の目盛り（例: 50mm）
- 鉄道会社のロゴ・商標・車両の塗装は入れない

## 認証と置き方

- 環境変数でトークンを設定した場合は、`Authorization: Bearer <トークン>` を確かめる（SenroLab の `PAPERCRAFT_API_TOKEN` と同じ値）。未設定なら認証なし。
- SenroLab と同じ内部ネットワークだけにつなぎ、ポートは公開しない。例:

```yaml
services:
  papercraft:
    image: ghcr.io/ueemon/ai-paper-modelar:stable
    expose: ["8086"]
    networks: [prod-edge]
  nine-gage:
    environment:
      PAPERCRAFT_URL: http://papercraft:8086
```

## 動作確認

```sh
curl -s http://localhost:8086/v1/nets -H 'Content-Type: application/json' -d '{
  "source":"senrolab","scale":"1/150","paper":"A4",
  "object":{"name":"テストトンネル","kind":"tunnel","length":248,"width":60,"height":40,"note":""},
  "notice":"SenroLab のシミュレーション上の仮オブジェクトです。"
}'
```
