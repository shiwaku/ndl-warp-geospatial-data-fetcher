"""候補URLの発見。当時のページは cp932 なので、まず正しく読めることが前提。"""

from __future__ import annotations

import httpx
from conftest import FIXTURES, TIMESTAMP, make_client, read_fixture

from warpgeo.discover import decode_html, default_scope, discover, extract_links

LISTING_URL = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/download.html"
LISTING_BYTES = (FIXTURES / "listing_cp932.html").read_bytes()


def test_cp932のページを読める():
    html = decode_html(LISTING_BYTES)
    assert "地下水データダウンロード" in html
    assert "関東地方のシェープファイル" in html


def test_文字コード宣言が無ければ推測する():
    assert "地下水" in decode_html("<html><body>地下水</body></html>".encode("cp932"))
    assert "地下水" in decode_html("<html><body>地下水</body></html>".encode())
    assert "地下水" in decode_html("<html><body>地下水</body></html>".encode("euc-jp"))


def test_相対リンクを原URLに対して解決する():
    """`id_` で取れば当時のオリジナルHTMLがそのまま来るので、書き換え規則を追う必要がない。"""
    links = dict(extract_links(decode_html(LISTING_BYTES), LISTING_URL))
    assert "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip" in links
    assert "http://tochi.mlit.go.jp/tockok/other/readme.html" in links  # ルート相対
    assert "http://example.jp/outside.zip" in links  # 絶対


def test_リンクテキストも拾う():
    links = dict(extract_links(decode_html(LISTING_BYTES), LISTING_URL))
    assert links["http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip"] == (
        "関東地方のシェープファイル"
    )


def test_アンカーやmailtoは無視する():
    html = '<a href="#top">上へ</a><a href="mailto:a@b.jp">連絡</a><a href="a.kml">地図</a>'
    urls = [u for u, _ in extract_links(html, "http://x.jp/p/index.html")]
    assert urls == ["http://x.jp/p/a.kml"]


def test_既定スコープは起点のディレクトリ():
    assert default_scope(LISTING_URL) == "http://tochi.mlit.go.jp/tockok/tochimizu/F9/"


def _handler(pages: dict[str, bytes], log: list[str] | None = None):
    wrapper = read_fixture("wrapper_kantou.html")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if log is not None:
            log.append(url)
        path = url.split("warp.ndl.go.jp", 1)[1]
        if path.startswith("/web/"):
            return httpx.Response(200, text=wrapper)
        if "id_/" in path:
            original = path.split("id_/", 1)[1]
            if original in pages:
                return httpx.Response(200, content=pages[original],
                                      headers={"Content-Type": "text/html"})
            return httpx.Response(404)
        return httpx.Response(404)

    return handler


def test_一覧ページから候補を集める():
    client = make_client(_handler({LISTING_URL: LISTING_BYTES}))
    result = discover(client, LISTING_URL, TIMESTAMP, depth=0)

    urls = {c.url for c in result.candidates}
    assert "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip" in urls
    assert "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kinki.lzh" in urls
    assert "http://tochi.mlit.go.jp/tockok/other/readme.html" not in urls  # ただのHTML
    assert result.pages_visited == [LISTING_URL]


def test_スコア順に並ぶ():
    client = make_client(_handler({LISTING_URL: LISTING_BYTES}))
    result = discover(client, LISTING_URL, TIMESTAMP, depth=0)
    scores = [c.score for c in result.candidates]
    assert scores == sorted(scores, reverse=True)


def test_スコープ外のページは辿らない():
    """`readme.html` は F9/ の外なので、depth を上げても巡回しない。"""
    other = "http://tochi.mlit.go.jp/tockok/other/readme.html"
    client = make_client(_handler({LISTING_URL: LISTING_BYTES, other: b"<html></html>"}))
    result = discover(client, LISTING_URL, TIMESTAMP, depth=3)
    assert result.pages_visited == [LISTING_URL]


def test_巡回上限で打ち切る():
    index = b'<html><body><a href="a.html">1</a><a href="b.html">2</a></body></html>'
    pages = {
        LISTING_URL: index,
        "http://tochi.mlit.go.jp/tockok/tochimizu/F9/a.html": b"<html></html>",
        "http://tochi.mlit.go.jp/tockok/tochimizu/F9/b.html": b"<html></html>",
    }
    client = make_client(_handler(pages))
    result = discover(client, LISTING_URL, TIMESTAMP, depth=2, max_pages=2)
    assert len(result.pages_visited) == 2


def test_取得できないページは失敗として記録して続行():
    pages = {LISTING_URL: '<html><body><a href="gone.html">欠落</a></body></html>'.encode()}
    client = make_client(_handler(pages))
    result = discover(client, LISTING_URL, TIMESTAMP, depth=1)
    assert len(result.pages_failed) == 1
    assert result.pages_visited == [LISTING_URL]
