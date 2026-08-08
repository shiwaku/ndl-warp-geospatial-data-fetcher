# WARP の機械アクセス仕様メモ

国立国会図書館 WARP（インターネット資料収集保存事業）に機械的にアクセスするために
必要な事実をまとめたもの。**公式ドキュメントに書かれていないことが多い**ため、
実際にリクエストを投げて確かめた結果を残す。

検証日: 2026-08-07 / 検証対象は主に `tochi.mlit.go.jp`（2009年収集分）と
`www.maebashi-it.ac.jp`（2011・2012年収集分）。

WARP 側の実装が変われば当然これらも変わる。日付とともに読むこと。

---

## 1. URL の3形式

| 形式 | 返るもの |
|---|---|
| `/collections/timemap/{原URL}` | TimeMap（`application/link-format`） |
| `/collections/{原URL}` | TimeGate（302 で `/web/latest/...` へ） |
| `/web/{ts}/{原URL}` | **閲覧用HTML**（pywb の iframe を含むラッパー） |
| `/{コレクションID}/{ts}id_/{原URL}` | **生データ**（実バイト） |

`{ts}` は14桁（`YYYYMMDDhhmmss`）。桁を減らしても最も近い収集へ丸められる。

## 2. 生データ取得にはコレクションIDが要る

pywb の raw modifier `id_` は `/web/` 配下では**効かない**。

```console
$ curl -o /dev/null -w '%{http_code}\n' \
    'https://warp.ndl.go.jp/web/20090217012940id_/http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip'
500

$ curl -o /dev/null -w '%{http_code} %{content_type}\n' \
    'https://warp.ndl.go.jp/20090319/20090217012940id_/http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip'
200 application/zip
```

そして**コレクションID（上例の `20090319`）は TimeMap に含まれていない。**
入手経路は閲覧用HTML内の iframe だけ:

```html
<iframe ... id="pywb-frame" class="warp-frame"
        src="/20090319/20090217012940/http://tochi.mlit.go.jp/...">
```

つまり生データ1本につき HTML 1本（36KB程度）を余計に取ることになる。
ただしコレクションIDは **(サイト, 収集回) 単位**なので同一クロール内では使い回せる。
実測では地域別 zip 8本の取得で、閲覧用HTMLの取得は8回→1回に減った。

なお `/web/{ts}/` を `id_` 無しで zip に対して呼ぶと、zip ではなく閲覧用HTMLが
200 で返る。**バイト列が期待した形式かを必ず確かめること。**
HTML を zip として保存してしまうと、後段で原因不明の展開エラーになる。

### 軽い解決手段は見つかっていない

`/web/{ts}/` はリダイレクトせず HTML を直接 200 で返すため、
`Location` ヘッダからコレクションIDを拾う道は無い（2026-08-08 実測）。

```console
$ curl -s -I 'https://warp.ndl.go.jp/web/20090217012940/http://tochi.mlit.go.jp/.../kantou.zip'
HTTP/2 200
content-type: text/html;charset=UTF-8      ← リダイレクトしない
```

TimeGate の Link ヘッダにも出ない。現状、36KB の HTML 本文を取る以外の道は無い。

## 2.5 生データURLへの HEAD は効く（Range は効かない）

**`/{コレクションID}/{ts}id_/` への HEAD は 200 を返し、
`Content-Length` と `Content-Type` が付く**（2026-08-08 実測）。

```console
$ curl -s -I 'https://warp.ndl.go.jp/20090319/20090217012940id_/http://tochi.mlit.go.jp/.../kantou.zip'
HTTP/2 200
content-type: application/zip
content-length: 859109
```

本文を落とさずに大きさと種別が判るので、**収集回ごとの中身の充実度を
ダウンロードせずに比べられる**（`warpgeo timemap --sizes` がこれを使う）。
`Content-Type` が `text/html` なら、収集時点でファイルが無く
エラーページが保存されている、と判断できる。

ただしコレクションIDの解決は依然として要るので、1つの収集回を測るのに
**2リクエスト**（閲覧用HTML + HEAD）かかる。

一方 **`Range` は受け付けない。** `Range: bytes=0-0` を付けると 404 が返る。

```console
$ curl -s -o /dev/null -w '%{http_code}\n' -H 'Range: bytes=0-0' \
    'https://warp.ndl.go.jp/20090319/20090217012940id_/http://tochi.mlit.go.jp/.../kantou.zip'
404
```

先頭数バイトだけ見て形式を判別する、といった使い方はできない。

## 3. TimeMap は使えるが、収集回はURLごとに違う

```console
$ curl 'https://warp.ndl.go.jp/collections/timemap/http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip'
<http://tochi.mlit.go.jp/.../kantou.zip>; rel="original",
...
<https://warp.ndl.go.jp/web/20041111072814/...>; rel="first memento"; datetime="Thu, 11 Nov 2004 07:28:14 GMT",
<https://warp.ndl.go.jp/web/20090217012940/...>; rel="memento"; datetime="Tue, 17 Feb 2009 01:29:40 GMT",
...
```

同じディレクトリでも収集回数が揃わない:

| URL | 収集回 |
|---|---|
| `F9/download.html`（一覧ページ） | 1回（2004-11-11 のみ） |
| `F9/data/kantou.zip`（実体） | 14回（2004-11-11 〜 2011-03-02） |

**「どの収集回のHTMLから辿るか」と「どの収集回の実体を取るか」は別問題。**
一覧ページの最新キャプチャに載っているリンクが、目当ての実体の最良キャプチャとは限らない。

解析上の注意: link-format の値には `datetime="Tue, 17 Feb 2009 01:29:40 GMT"` のように
**カンマが含まれる**。素朴な `split(",")` は壊れる。

### 既知の不具合: パーセントエンコードを含むURL

```console
$ curl -o /dev/null -w '%{http_code}\n' \
    'https://warp.ndl.go.jp/collections/timemap/http://www.maebashi-it.ac.jp/~yuzawa/paper%2069.pdf'
500
```

TimeGate（`/collections/{原URL}`）も同じく 500。
一方で**生データの取得（閲覧用HTML → `id_`）は問題なく通る**ため、
収集日時が別途分かっていれば取得自体は可能。

## 4. URL の前方一致列挙はできない

Wayback の CDX API に相当するものが存在しない。

```console
$ curl -o /dev/null -w '%{http_code}\n' 'https://warp.ndl.go.jp/cdx?url=example.jp*'
404
$ curl -o /dev/null -w '%{http_code}\n' 'https://warp.ndl.go.jp/timemap/cdxj/example.jp'
404
```

「このディレクトリ配下のアーカイブ済みURL全部」は原理的に引けない。
発見は (a) 既知URLの TimeMap、(b) アーカイブ済みHTMLのクロール、(c) 全文検索 の組み合わせになる。

クロールする場合、`id_` で取れば**当時のオリジナルHTMLがそのまま**手に入るので、
pywb によるリンク書き換え規則を追う必要がない。相対リンクを原URLに対して解決すればよい。

## 5. 全文検索

```
GET /search?keyword={語}&target=internet&target=inlibrary&size=20&from=0
```

### `target` は必須

**`target` を付けないと、何を検索しても機械的に「0件」を返す。**
エラーにならず正常な検索結果ページとして 0件 が返るため、
これを知らないと「WARPには何も無い」と誤って結論してしまう。

```console
$ ...'/search?keyword=国土交通省'                                   → 検索結果 0件
$ ...'/search?keyword=国土交通省&target=internet&target=inlibrary'  → 検索結果 123,386,417件
```

`internet` はインターネット公開分、`inlibrary` は館内限定分。

### パラメータ

| 名前 | 意味 |
|---|---|
| `keyword` | 検索語 |
| `target` | `internet` / `inlibrary`（**複数指定・省略不可**） |
| `size` | 1ページの件数（最大100） |
| `from` | 開始位置。**ページングはこれ**（`page` `offset` `start` は効かない） |
| `collapse` | 空=URL単位でまとめる（既定） / `target`=サイト単位 / `owner`=公開者単位 / `none`=まとめない |
| `sort` | 空=適合度順 / `latest` / `oldest` / `url` |

`/search/update` は同じパラメータで結果部分のHTML断片だけを返す（htmx 用、約半分のサイズ）。
ただし**総ヒット数を含まない**ため、ページングの終端判定には使えない。

### 索引されているのは本文テキストだけ

zip や shp は中身がテキストでないため、全文検索にはまず出てこない。
検索で見つかるのは**配布ページのほう**。
「検索でデータファイルを探す」のではなく「検索で配布ページを見つけ、そこから辿る」のが正しい使い方。

例外として PDF は本文が抽出されており検索に出る（論文などはこれで見つかる）。

### 検索結果の日時は JST

検索結果に現れる `/web/{ts}/` の `{ts}` は **JST**、
アーカイブの正規タイムスタンプ（TimeMap と `/{コレクションID}/{ts}id_/` が使う値）は **UTC**。
ちょうど9時間ずれる。

| 検索結果の表示 | 実際の収集日時 |
|---|---|
| `20110311061948` | `20110310211948` |
| `20120609183138` | `20120609093138` |

`/web/` は最も近い収集へ丸めるのでそのまま渡す分には動くが、
**この値で `/{コレクションID}/{ts}id_/` を直接組んではいけない。**
正規の日時は閲覧用HTMLの iframe から読み直すこと。

## 6. 言語

`Accept-Language` を送らないと英語UIが返り、リンクが `/en/web/...` になる。
`Accept-Language: ja` を送るか、パーサ側で `/en` `/ja` プレフィックスを許容すること。

## 7. アクセス制限

### robots.txt

```
User-agent: JAEA-FNAA
Disallow:

User-agent: *
Disallow: /search
Disallow: /en/search
Disallow: /web/
Disallow: /en/web/
Disallow: /20
Disallow: /collections/
```

一般のUAに対しては、機械アクセスに使う経路がすべて Disallow されている。

### WARP ヘルプの記載

* API利用に手続きは不要
* **大規模・継続的なリクエストはIPブロックの対象**
* 継続的に利用する場合は問い合わせフォームから連絡することが推奨されている
* 取得物の著作権は元の権利者に帰属する

出典: <https://warp.ndl.go.jp/info/WARP_help.html>

### 実務上の指針

低レート（1リクエスト2秒以上）・直列・件数上限つき・取得済みは再取得しない、
そして識別可能な User-Agent で名乗ること。
網羅的なクロールをする道具ではない。
