"""候補URLの発見（Layer 1）。

WARP には URL の前方一致列挙APIが無い（CDX 相当が存在しない）。
「このディレクトリ配下のアーカイブ済みURL全部」は原理的に引けないので、
アーカイブされたHTMLを実際に辿ってリンクを拾うしかない。

ここで効いてくるのが `id_` による生データ取得である。閲覧用の
`/web/{ts}/` が返す HTML は pywb によってリンクが書き換えられているが、
`id_` で取れば**当時のオリジナルHTMLがそのまま**手に入る。
相対リンクを原URLに対して解決すればよく、書き換え規則を追う必要がない。
"""

from __future__ import annotations

import logging
import re
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .client import WarpClient
from .errors import WarpError
from .fetch import fetch_raw
from .formats import classify_url
from .resolve import CaptureResolver
from .store import RawStore
from .timemap import get_timemap
from .urls import parse_target

log = logging.getLogger("warpgeo")

# 辿る価値のあるページ（拡張子が無い＝ディレクトリ index も含む）
_PAGE_EXTENSIONS = frozenset(
    {"", ".html", ".htm", ".shtml", ".php", ".asp", ".aspx", ".jsp", ".cgi"}
)
_META_CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([\w-]+)""", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    """取得候補。まだ取っていない。"""

    url: str
    source_page: str
    link_text: str
    timestamp: str
    format_key: str | None
    score: int
    reasons: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "source_page": self.source_page,
            "link_text": self.link_text,
            "timestamp": self.timestamp,
            "format_key": self.format_key,
            "score": self.score,
            "reasons": list(self.reasons),
        }


@dataclass
class DiscoverResult:
    candidates: list[Candidate]
    pages_visited: list[str]
    pages_failed: list[tuple[str, str]]
    timestamp: str


class _LinkParser(HTMLParser):
    """`<a href>` とそのテキストを拾う。依存を増やしたくないので stdlib で足りる範囲。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href:
            self._flush()
            self._href = href

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a":
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def _flush(self) -> None:
        if self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
        self._href = None
        self._text = []

    def close(self) -> None:  # noqa: D102
        super().close()
        self._flush()


def decode_html(data: bytes) -> str:
    """2000年代の日本のページは cp932 / euc-jp が普通。meta charset を見て決める。"""
    declared = None
    if m := _META_CHARSET.search(data[:4096]):
        declared = m.group(1).decode("ascii", "ignore").lower()

    candidates = [declared] if declared else []
    candidates += ["utf-8", "cp932", "euc-jp", "iso-2022-jp"]
    for encoding in candidates:
        if not encoding:
            continue
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("cp932", errors="replace")


def extract_links(html: str, page_url: str) -> list[tuple[str, str]]:
    """`(絶対URL, リンクテキスト)` を返す。相対リンクは原URLに対して解決する。"""
    parser = _LinkParser()
    parser.feed(html)
    parser.close()

    out: list[tuple[str, str]] = []
    for href, text in parser.links:
        href = href.strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        absolute = urljoin(page_url, href)
        if not absolute.startswith(("http://", "https://")):
            continue
        out.append((absolute.split("#", 1)[0], text))
    return out


def default_scope(url: str) -> str:
    """起点URLのディレクトリを既定スコープにする。"""
    split = urlsplit(url)
    path = split.path.rsplit("/", 1)[0] + "/"
    return f"{split.scheme}://{split.netloc}{path}"


def _in_scope(url: str, scope: str) -> bool:
    return url.startswith(scope)


def _is_page(url: str) -> bool:
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1].lower()
    ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    return ext in _PAGE_EXTENSIONS


def discover(
    client: WarpClient,
    start_url: str,
    timestamp: str | None = None,
    *,
    depth: int = 1,
    scope: str | None = None,
    max_pages: int = 50,
    max_candidates: int = 2000,
    min_score: int = 1,
    store: RawStore | None = None,
    resolver: CaptureResolver | None = None,
) -> DiscoverResult:
    """起点ページから辿って、地理空間データらしいURLを集める。

    取得はしない。**候補を出すだけ**。実際に落とすかどうかは人が決める。

    Args:
        depth: 起点からリンクを辿る深さ。0 なら起点ページのリンクだけ見る。
        scope: この接頭辞に一致するURLだけ対象にする。既定は起点のディレクトリ。
        max_pages: 巡回するHTMLの上限。WARP に負荷をかけないための歯止め。
        min_score: `formats.classify_url` のスコア閾値。
    """
    target = parse_target(start_url)
    original_start = target.original_url
    timestamp = timestamp or target.timestamp

    if timestamp is None:
        timemap = get_timemap(client, original_start)
        timestamp = timemap.latest().timestamp
        log.info("収集日時の指定が無いので %s を使う（全%d回）", timestamp, len(timemap))

    scope = scope or default_scope(original_start)
    resolver = resolver or CaptureResolver(client)

    queue: deque[tuple[str, int]] = deque([(original_start, 0)])
    seen_pages: set[str] = {original_start}
    seen_candidates: set[str] = set()

    candidates: list[Candidate] = []
    visited: list[str] = []
    failed: list[tuple[str, str]] = []

    while queue and len(visited) < max_pages and len(candidates) < max_candidates:
        page_url, page_depth = queue.popleft()
        try:
            result = fetch_raw(
                client, page_url, timestamp, store=store, resolver=resolver
            )
        except WarpError as exc:
            log.warning("巡回できず: %s (%s)", page_url, exc)
            failed.append((page_url, str(exc)))
            continue

        visited.append(page_url)
        html = decode_html(result.data)
        found_ts = result.capture.timestamp

        for link_url, link_text in extract_links(html, page_url):
            if link_url in seen_candidates:
                continue

            classification = classify_url(link_url, link_text)
            if classification.score >= min_score:
                seen_candidates.add(link_url)
                candidates.append(
                    Candidate(
                        url=link_url,
                        source_page=page_url,
                        link_text=link_text,
                        timestamp=found_ts,
                        format_key=classification.format.key if classification.format else None,
                        score=classification.score,
                        reasons=classification.reasons,
                    )
                )
                if len(candidates) >= max_candidates:
                    log.warning("候補が上限 %d 件に達したので打ち切った", max_candidates)
                    break

            if (
                page_depth < depth
                and link_url not in seen_pages
                and _in_scope(link_url, scope)
                and _is_page(link_url)
            ):
                seen_pages.add(link_url)
                queue.append((link_url, page_depth + 1))

    if queue:
        log.warning("巡回上限 %d ページに達したので %d ページを残して打ち切った",
                    max_pages, len(queue))

    candidates.sort(key=lambda c: (-c.score, c.url))
    return DiscoverResult(
        candidates=candidates, pages_visited=visited, pages_failed=failed, timestamp=timestamp
    )
