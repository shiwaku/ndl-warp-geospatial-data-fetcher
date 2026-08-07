# テストの構成

テストは**3層**に分かれている。どれも目的が違うので、混ぜて読まないこと。

| 層 | 対象 | ネットワーク | 実行 |
|---|---|---|---|
| ユニット | 純粋な関数（解析・判定） | なし | `pytest`（既定） |
| モック | WARP とのやりとり | `httpx.MockTransport` + 記録済み応答 | `pytest`（既定） |
| 実データ | 取得済みシェープファイル8本 | なし | `pytest`（既定） |
| 疎通 | 本物の WARP | **あり** | `pytest -m live`（手動のみ） |

**CI は WARP を叩かない。** 公開リポジトリのCIがアーカイブ機関に定期アクセスするのは
避けたい事態そのもの。`live` マーカーは `pyproject.toml` で既定から除外してある。

```console
$ pytest              # 328件。WARP には接続しない
$ pytest -m live      # 3件。本物の WARP に数リクエスト投げる
```

## 任意依存の有無で2通り回す

`[convert]`（geopandas / pyproj など）を入れない構成では、
FlatGeobuf・GeoParquet と、測地系が本当に違う場合の座標変換のテストが skip される
（7件）。**GeoJSON までは依存なしで動く**ことが設計の要なので、
CI は2つのジョブで両方を回している。

| ジョブ | インストール | 効果 |
|---|---|---|
| `test` | `.[dev]` | 依存なしの経路。3.11 / 3.12 / 3.13 |
| `test-convert` | `.[dev,convert]` | FGB・Parquet・測地系変換の経路 |

片方だけ回していると、どちらかの経路が黙って壊れる。

**環境に依存する文面をテストで縛らないこと。** `.lzh` の展開は
`lhafile` / `lha` / `7z` のどれがあるかで失敗の文面が変わる。
GitHub のランナーには `7z` があるので、文面で縛ると CI だけ落ちる（実際に落とした）。
確かめるのは「理由が付いていること」で、理由の書き方ではない。

## ファイル配置

```
conftest.py                     モック用の道具（make_client / warp_handler）と
                                合成データの組み立て（make_zip / make_shp / make_dbf）

fixtures/                       WARP から記録した実際の応答
  timemap_kantou.link             TimeMap（収集14回）
  timemap_single.link             TimeMap（収集1回）
  wrapper_kantou.html             閲覧用HTMLの iframe 部分
  search_paper.html               検索結果（2件）
  listing_cp932.html              当時の一覧ページを模した cp932 のHTML

data/groundwater2003/           実データ。★リポジトリ唯一の WARP 由来データ
  *.zip                           取得したままのシェープファイル8本（4.6MB）
  expected.jsonl                  原URL・収集日時・sha256・点数
  fetch.py                        WARP から取り直す／sha256 を突合する
  README.md                       出典・権利・データの注意点

test_urls.py                    URL の組み立てと解釈
test_timemap.py                 TimeMap（link-format）の解析
test_formats.py                 形式レジストリ（拡張子・マジックバイト）
test_store.py                   保管と来歴
test_resolve.py                 コレクションIDの解決
test_fetch.py                   生データ取得（ラッパー検知・キャッシュ）
test_discover.py                クロールと候補抽出
test_search.py                  全文検索の解析
test_encoding.py                文字コード判定（cp932 / euc-jp / utf-8）
test_archive.py                 アーカイブ展開と cp932 ファイル名復元
test_shapefile.py               shp / dbf の自前パーサ
test_identify.py                素性判定（形式・測地系・座標品質）
test_convert.py                 変換（二重変換の禁止・来歴の埋め込み・幾何）
test_cli_identify.py            identify コマンド（WARP を叩かないこと）
test_cli_convert.py             convert コマンド（断ったものが必ず出ること）
test_groundwater2003.py         実データによる回帰テスト
test_repo_hygiene.py            リポジトリ自体の健全性（下記）
test_live.py                    本物の WARP への疎通（live マーカー）
```

## test_repo_hygiene.py

`warpgeo` のコードではなく、**リポジトリの状態**を検査する。
ローカルでは何の異常も出ないのに公開すると壊れている、という種類の事故を止める。

実際に2件やらかしたので置いてある。

- `LICENSE` に日本語の但し書きを足したら、GitHub のライセンス判定が
  MIT から `Other` (NOASSERTION) に落ちた
- `.gitignore` の `data/` にアンカーが無く `tests/data/` まで巻き添えで無視され、
  テストデータが1バイトもコミットされていなかった

あわせて「WARP 由来のデータが `tests/data/` の外に置かれていないか」も見ている。

`test_*.py` はモジュール名が `warpgeo/` の対応するモジュールと1対1になっている。
`test_groundwater2003.py`・`test_cli_*.py`・`test_live.py` だけが例外で、
こちらは層をまたぐ。

## fixtures と data の違い

紛らわしいので分けてある。

- **`fixtures/`** — WARP の**応答**を記録したもの。「WARP がこう返してくる」ことを
  再現するために使う。中身は HTML と link-format で、地理空間データではない。
- **`data/`** — WARP から取得した**中身**そのもの。「実データはこういう形をしている」ことを
  確かめるために使う。合成した fixture では cp932 のファイル名や
  28バイト固定長レコードのような性質は再現できない。

fixtures を増やすのは構わない。**data を増やすのは避けること**——
道具のリポジトリはデータを溜める場所ではない（`DESIGN.md` 7.2 参照）。

## モックの書き方

`conftest.py` の `warp_handler()` が WARP の3種類のエンドポイントを模す。

```python
from conftest import make_client, warp_handler

def test_なにか():
    log: list[str] = []
    client = make_client(warp_handler(log=log))
    ...
    assert any("/collections/timemap/" in u for u in log)
```

`log` を渡すと投げられたURLが順に入るので、
「余計なリクエストを投げていないか」を検証できる。
この道具では**リクエスト数そのものが仕様**なので、そこを確かめるテストが何本かある。

## 合成データの書き方

Layer3（展開・素性判定）は、実データでは再現できない壊れ方も扱う必要がある——
途中で切れた shp、削除フラグの立ったレコード、入れ子の書庫、上限に当たる件数。
その材料は `conftest.py` に集約してある。

```python
from conftest import make_zip, make_shp, make_dbf

data = make_zip({"関東.shp": make_shp([(139.0, 35.0)])}, cp932_names=True)
```

`cp932_names=True` は、当時の Windows 製ツールと同じ「UTF-8 フラグを立てずに
cp932 のバイト列を名前に書く」書き方を再現する。`zipfile` の公開APIは
非ASCIIの名前を必ず UTF-8＋フラグで書いてしまうので、
`conftest.Cp932ZipInfo` で内部メソッドを差し替えている。
**実データの壊れ方を合成で再現するために必要な細工**であって、
本番のコードがこれに依存しているわけではない。
