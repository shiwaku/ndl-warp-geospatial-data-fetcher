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

## この先（Layer 3 / 4 が未実装の部分）

取得したあとに必要になる処理は、まだこの道具には入っていない。
先行事例では次のような扱いをしている。参考にすること。

- **zip内ファイル名が cp932** — `name.encode("cp437").decode("cp932")` で復元する
- **座標系** — `S_TKY2JGD` 列があり、日本測地系から JGD2000 へ**変換済み**。
  EPSG:4326 として扱ってよい。**二重変換しないこと**
  （日本測地系とみなして再変換すると北483m・西334mの系統ズレが出る）
- **座標の品質** — 27.8%（16,081行）は市区町村代表点へのフォールバックで実位置ではない。
  同一座標に町名の異なる複数行が重なっていることで判別できる
- **数値列の 0 埋め** — 空欄が 0 で埋められており真の 0 と区別できない。
  水質や揚水量の集計には現行版を使うこと
