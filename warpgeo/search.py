"""WARP の全文検索（Layer 1 の発見モードその2）。

URL が分かっていない段階で当たりを付けるための手段。TimeMap は既知URLにしか使えず、
クロールは起点が必要なので、「そもそもどこにあるか」を探すのはこれしかない。

    GET /search?keyword=...&target=internet&target=inlibrary&size=20&from=0

**`target` が無いと何を検索しても機械的に 0件 を返す。** ドキュメントに記載が無く、
UI のフォームを読まないと分からない。これを知らないと「WARPには何も無い」と
誤って結論してしまう。

`/search/update` は同じパラメータで結果部分のHTML断片だけを返す（htmx 用）。
ページ全体より軽いのでこちらを使う。

注意（robots.txt）:
    WARP の robots.txt は `/search` を Disallow している。この道具は低レート・
    件数限定の調査利用を前提にしており、既定でも 1件あたり2秒空ける。
    網羅的なクロールに使ってはいけない。

注意（タイムスタンプ）:
    検索結果のURLに現れる日時は **JST** で、アーカイブの正規タイムスタンプ（UTC）とは
    9時間ずれる。`/web/` は最も近い収集へ丸めるのでそのまま渡す分には動くが、
    これを使って `/{コレクションID}/{ts}id_/` を直接組んではいけない。
    正規の日時は resolve.py が閲覧用HTMLから読み直す。
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from .client import WarpClient
from .errors import WarpHTTPError
from .formats import classify_url

log = logging.getLogger("warpgeo")

DEFAULT_TARGETS = ("internet", "inlibrary")
MAX_PAGE_SIZE = 100

_TOTAL = re.compile(r"検索結果\s*([\d,]+)\s*件")
_ROW = re.compile(r'<div class="result-row\b.*?(?=<div class="result-row\b|\Z)', re.S)
# 言語プレフィックス（/en, /ja）が付くことがある。Accept-Language: ja を送っても
# 付いてくる場合があるので、どちらでも拾えるようにしておく。
_TITLE_LINK = re.compile(
    r'<h3[^>]*>\s*<a[^>]+href="(?:/(?:en|ja))?/web/(\d{14})/([^"]+)"[^>]*>(.*?)</a>', re.S
)
_WAID_LINK = re.compile(r'<a[^>]+href="(?:/(?:en|ja))?/waid/\d+"[^>]*>(.*?)</a>', re.S)
_MEMENTO_TS = re.compile(r'href="(?:/(?:en|ja))?/web/(\d{14})/')


@dataclass(frozen=True)
class SearchHit:
    original_url: str
    title: str
    site: str
    timestamps: tuple[str, ...]
    score: int = 0
    format_key: str | None = None

    def to_dict(self) -> dict:
        return {
            "url": self.original_url,
            "title": self.title,
            "site": self.site,
            # manifest として fetch に渡せるよう、代表の収集日時を timestamp に置く
            "timestamp": self.timestamps[0] if self.timestamps else None,
            "timestamps": list(self.timestamps),
            "score": self.score,
            "format_key": self.format_key,
        }


@dataclass
class SearchResult:
    keyword: str
    total: int
    hits: list[SearchHit]


def _strip_tags(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_results(page: str) -> tuple[int, list[SearchHit]]:
    """検索結果のHTML（全体でも `/search/update` の断片でも可）を解釈する。"""
    total_match = _TOTAL.search(page)
    total = int(total_match.group(1).replace(",", "")) if total_match else 0

    hits: list[SearchHit] = []
    for row in _ROW.finditer(page):
        chunk = row.group(0)
        title_match = _TITLE_LINK.search(chunk)
        if not title_match:
            continue
        original_url = html.unescape(title_match.group(2))
        title = _strip_tags(title_match.group(3))
        site_match = _WAID_LINK.search(chunk)
        timestamps = tuple(dict.fromkeys(_MEMENTO_TS.findall(chunk)))

        classification = classify_url(original_url, title)
        hits.append(
            SearchHit(
                original_url=original_url,
                title=title,
                site=_strip_tags(site_match.group(1)) if site_match else "",
                timestamps=timestamps,
                score=classification.score,
                format_key=classification.format.key if classification.format else None,
            )
        )
    return total, hits


def search(
    client: WarpClient,
    keyword: str,
    *,
    size: int = 20,
    start: int = 0,
    targets: tuple[str, ...] = DEFAULT_TARGETS,
    sort: str | None = None,
    collapse: str | None = "",
) -> SearchResult:
    """1ページ分を検索する。

    Args:
        targets: `internet`（インターネット公開）と `inlibrary`（館内限定）。
            **省略不可**。空にすると WARP は 0件 を返す。
        collapse: 同一URL/サイトのまとめ方。空文字（既定）は**URL単位でまとめる**。
            `none` にすると収集回ごとに別の行になり、同じURLが何度も出てくる。
            `target`（サイト単位）、`owner`（公開者単位）も指定できる。
        sort: `latest` / `oldest` / `url` / None（適合度順）。
    """
    if not targets:
        raise ValueError("targets が空。WARP は target 指定が無いと 0件 を返す")

    params = [("keyword", keyword)]
    params += [("target", t) for t in targets]
    params += [("size", str(min(size, MAX_PAGE_SIZE))), ("from", str(start))]
    if sort:
        params.append(("sort", sort))
    if collapse is not None:
        params.append(("collapse", collapse))

    # `/search/update` は htmx 用の結果断片で軽いが、総ヒット数を含まない。
    # 総数が分からないとページングの終端を判断できないので、全体ページを使う。
    url = "/search?" + urlencode(params, quote_via=quote)
    response = client.get(url, accept="text/html")
    if response.status_code != 200:
        raise WarpHTTPError(response.status_code, url)

    total, hits = parse_results(response.text)
    return SearchResult(keyword=keyword, total=total, hits=hits)


def search_iter(
    client: WarpClient, keyword: str, *, limit: int = 20, page_size: int = 20, **kwargs
) -> SearchResult:
    """`limit` 件に達するまでページを繰る。

    総ヒット数は数万件になりうるので、上限は呼び出し側が必ず決めること。
    """
    collected: list[SearchHit] = []
    total = 0
    start = 0
    while len(collected) < limit:
        page = search(client, keyword, size=min(page_size, limit - len(collected)),
                      start=start, **kwargs)
        total = page.total
        if not page.hits:
            break
        collected.extend(page.hits)
        start += len(page.hits)
        if start >= total:
            break

    if total > len(collected):
        log.info("全%d件のうち %d 件だけ取得した", total, len(collected))
    return SearchResult(keyword=keyword, total=total, hits=collected[:limit])
