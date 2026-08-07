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
$ pytest              # 144件。WARP には接続しない
$ pytest -m live      # 3件。本物の WARP に数リクエスト投げる
```

## ファイル配置

```
conftest.py                     モック用の道具（make_client / warp_handler）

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
`test_groundwater2003.py` と `test_live.py` だけが例外で、こちらは層をまたぐ。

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
