"""全文検索。`target` を落とすと黙って 0件 になるのが最大の罠。"""

from __future__ import annotations

import httpx
import pytest
from conftest import make_client, read_fixture

from warpgeo.search import parse_results, search, search_iter

PAPER_URL = "http://www.maebashi-it.ac.jp/~yuzawa/paper%2069.pdf"


@pytest.fixture
def page():
    return read_fixture("search_paper.html")


def test_件数と結果を取り出せる(page):
    total, hits = parse_results(page)
    assert total == 2
    assert len(hits) == 2


def test_原URLとサイト名を取り出せる(page):
    _, hits = parse_results(page)
    hit = next(h for h in hits if h.original_url == PAPER_URL)
    assert hit.site == "前橋工科大学"
    assert hit.format_key == "pdf"


def test_同一URLの収集回がまとまる(page):
    """collapse を既定（URL単位）にしておくと、1行に収集日時が並ぶ。"""
    _, hits = parse_results(page)
    hit = next(h for h in hits if h.original_url == PAPER_URL)
    assert set(hit.timestamps) == {"20120609183138", "20110311061948"}


def test_PDFは拡張子だけでは候補にしない(page):
    """文書まで拾い始めるとキリがない。手がかり語があれば別途スコアが付く。"""
    _, hits = parse_results(page)
    hit = next(h for h in hits if h.original_url == PAPER_URL)
    assert hit.score == 0


def test_英語UIのリンクでも解釈できる(page):
    """Accept-Language を送っても /en/web/... が返ることがある。"""
    _, hits = parse_results(page.replace('href="/web/', 'href="/en/web/'))
    assert any(h.original_url == PAPER_URL for h in hits)


def test_結果が無ければ空(page):
    total, hits = parse_results("<html><body>検索結果 0件</body></html>")
    assert total == 0
    assert hits == []


def test_targetを必ず送る(page):
    """target が無いと WARP は何を検索しても 0件 を返す。省略できてはいけない。"""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, text=page)

    search(make_client(handler), "観光地")
    assert "target=internet" in sent[0]
    assert "target=inlibrary" in sent[0]


def test_targetを空にしたら例外(page):
    client = make_client(lambda r: httpx.Response(200, text=page))
    with pytest.raises(ValueError):
        search(client, "観光地", targets=())


def test_ページングはfromで行う(page):
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, text=page)

    search(make_client(handler), "観光地", start=40)
    assert "from=40" in sent[0]


def test_総件数に達したら繰るのをやめる(page):
    """全2件しか無いのに limit=100 でも延々と叩きに行かない。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text=page)

    result = search_iter(make_client(handler), "観光地", limit=100)
    assert result.total == 2
    assert len(result.hits) == 2
    assert len(calls) == 1
