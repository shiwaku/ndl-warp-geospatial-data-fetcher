# 実例: 国土交通省 地下水データベース 2003年版（座標付き）

WARP にしか残っていない地理空間データを、発見から取得まで一通り辿る実例。
最後まで通すと、[mlit-groundwater-well-registry](https://github.com/shiwaku/mlit-groundwater-well-registry)
が使ったのと同じシェープファイル 8本（合計 57,847 点）が手に入る。

## 背景

国土交通省の全国地下水資料台帳（深井戸）は、現在配布されている都道府県別 zip では
X/Y 列が全行空になっている。2011年頃まで併せて配布されていた**地域別 zip 8本**は
中身がシェープファイルで、点フィーチャとして座標を持っていた。

配布元の `tochi.mlit.go.jp` は既に消滅しており、Wayback Machine にも地域別 zip は残っていない。
WARP の収集分だけが現存する。

## 手順

### 1. 一覧ページの収集回を確認する

```console
$ warpgeo timemap http://tochi.mlit.go.jp/tockok/tochimizu/F9/download.html
http://tochi.mlit.go.jp/tockok/tochimizu/F9/download.html
収集回: 1
  20041111072814  2004-11-11 07:28:14 UTC
```

一覧ページは**1回しか収集されていない**。

### 2. 実体ファイルの収集回を確認する

```console
$ warpgeo timemap http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip
収集回: 14
  20041111072814  2004-11-11 07:28:14 UTC
  20090217012940  2009-02-17 01:29:40 UTC
  20100402140457  2010-04-02 14:04:57 UTC
  ...
  20110302012512  2011-03-02 01:25:12 UTC
```

同じディレクトリなのに14回ある。
**一覧ページを辿る収集回と、実体を取る収集回は別に選ぶ**必要がある、という典型例。

### 3. 一覧ページから候補を集める

```console
$ warpgeo discover http://tochi.mlit.go.jp/tockok/tochimizu/F9/download.html \
      --depth 0 -o work/manifest.jsonl
  [1] zip        http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip
      «関東»
  [1] zip        http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/41.zip
      «佐 賀»
  ...
巡回 1 ページ / 失敗 0 / 候補 55 件（収集日時 20041111072814）
```

55件の内訳は**地域別 8本**（座標あり）と**都道府県別 47本**（座標なし・現行版に相当）。

候補のスコアはすべて 1 に留まる。リンクテキストが «関東» のような地名だけで、
「シェープファイル」のような手がかり語が無いため。
`fetch --min-score 2` などと絞ると**まるごと空振りする**ので注意。

### 4. 地域別8本だけを、2009年の収集回で取る

```console
$ python -c "
import json
rows = [json.loads(l) for l in open('work/manifest.jsonl', encoding='utf-8')]
keep = [r for r in rows if not r['url'].rsplit('/', 1)[-1][0].isdigit()]
for r in keep:
    r['timestamp'] = '20090217012940'
with open('work/manifest_region.jsonl', 'w', encoding='utf-8') as f:
    for r in keep:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
"

$ warpgeo fetch --manifest work/manifest_region.jsonl --output out/
  取得 c_shikoku.zip  308,935 bytes  [zip]  @20090217012940
  取得 chuubu.zip     730,457 bytes  [zip]  @20090217012940
  取得 hokkaido.zip   411,321 bytes  [zip]  @20090217012940
  取得 hokuriku.zip   763,531 bytes  [zip]  @20090217012940
  取得 kantou.zip     859,109 bytes  [zip]  @20090217012940
  取得 kinki.zip      628,461 bytes  [zip]  @20090217012940
  取得 kyuushuu.zip   384,044 bytes  [zip]  @20090217012940
  取得 touhoku.zip    484,675 bytes  [zip]  @20090217012940

成功 8（うちキャッシュ 0） / 失敗 0
コレクションID解決の節約: 7 リクエスト
```

「コレクションID解決の節約: 7」は、閲覧用HTMLの取得が8回で済むところ1回で済んだ、の意。
コレクションIDが (サイト, 収集回) 単位で共有できるおかげ。

### 5. 検証

```console
$ python -c "
import json, struct, zipfile
from pathlib import Path
total = 0
for line in open('work/index.jsonl', encoding='utf-8'):
    r = json.loads(line)
    z = zipfile.ZipFile(Path('work/raw') / f\"{r['sha256']}.bin\")
    shp = z.read([i for i in z.infolist() if i.filename.lower().endswith('.shp')][0])
    total += (len(shp) - 100) // 28
print(total)
"
57847
```

| zip | 点数 | 内部のファイル名（cp932） |
|---|---:|---|
| hokkaido.zip | 4,373 | 北海道.shp |
| touhoku.zip | 5,380 | 東北.shp |
| kantou.zip | 11,361 | 関東.shp |
| hokuriku.zip | 9,436 | 北陸.shp |
| chuubu.zip | 9,232 | 中部.shp |
| kinki.zip | 8,108 | 近畿.shp |
| c_shikoku.zip | 4,243 | 中国・四国.shp |
| kyuushuu.zip | 5,714 | 九州.shp |
| **合計** | **57,847** | |

### 5. 素性を確かめる

ここから先は WARP に繋がない。取得済みのバイト列を開くだけ。

```console
$ warpgeo identify
kantou.zip
  関東  [Shapefile] Point  11,361 件  cp932
      範囲 138.42186,33.10002 - 140.84361,37.10863
      測地系 JGD2000（変換済みフラグ列）/ EPSG:4612 / 測地系変換 不要
      ⚠ S_TKY2JGD が示すとおり測地系変換は済んでいる。**二重変換の禁止** — …
      座標品質 一意 4,936 / 同一地点 1,189 / 代表点の疑い 5,236（46.1%）
      注意 PH: 数値列の 77.2% が 0。空欄が 0 で埋められていれば真の 0 と区別できない
      註 prj が無い（座標系の宣言が原本に無い）
```

`S_TKY2JGD` 列があるので、このデータは**変換済み**だと判る。
`prj` は無いが、フラグ列がその代わりの根拠になっている。

### 6. GeoJSON にする

```console
$ warpgeo convert --to geojson -o out/
kantou.zip
  out/関東.geojson  11,361 地物  EPSG:4612 →（座標は変換なし） EPSG:4326
      根拠 JGD2000（変換済みフラグ列）
```

**座標は1点も動かない。** 変換済みのデータなので触る必要がなく、
JGD2000 と WGS84 の差は実用上無視できるため、宣言を EPSG:4326 に直すだけになる。
ここで日本測地系とみなして再変換すると、北483m・西334mの系統ズレが出る。

8本を変換すると合計 57,847 地物。来歴は成果物の `warpgeo` メンバに入る。

```console
$ python -c "
import json
doc = json.load(open('out/関東.geojson', encoding='utf-8'))
print(doc['warpgeo']['warp']['warp_raw_url'])
print(doc['warpgeo']['crs'])
"
https://warp.ndl.go.jp/20090319/20090217012940id_/http://tochi.mlit.go.jp/.../kantou.zip
{'source_epsg': 4612, 'target_epsg': 4326, 'transformed': False, ...}
```

## 原本の注意点

道具が印を付けるが、**直しはしない**。扱いは利用者が決めること。

- **座標系** — `S_TKY2JGD` 列のとおり日本測地系から JGD2000 へ変換済み。
  EPSG:4326 として扱ってよい。**二重変換しないこと**
- **座標の品質** — 同一座標に別の地名が積まれている行が 26.9%（15,569行）ある。
  市区町村代表点へのフォールバックで実位置ではない。
  変換後は `_position_quality` 列（`unique` / `site` / `fallback`）で区別できる。
  先行事例は 27.8%（16,081行）と報告しているが、判定基準が違うため数は一致しない
- **数値列の 0 埋め** — 空欄が 0 で埋められており真の 0 と区別できない。
  水質や揚水量の集計には現行版を使うこと。
  `convert` は既定で属性を文字列のまま出すので、0 を数値として鵜呑みにはしない
- **`TEMP` 列の混在** — 水温の行と地質柱状図の行が混ざっている
