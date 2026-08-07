"""生データの取得（Layer 2）。

この層は**形式を一切知らない**。zip だろうが lzh だろうが KML だろうが、
「WARP から原バイトを正しく取り、来歴を付けて保管する」ことだけを行う。
形式の話は formats.py と、その先の identify 層の仕事。

一番の落とし穴は、生データを要求したのに閲覧用HTMLが返ってくること。
黙って保存すると「HTMLをzipとして保存した壊れたファイル」が静かに混ざり、
後段で原因不明の展開エラーになる。必ず失敗として扱う。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC

from .client import WarpClient
from .errors import NotArchivedError, WarpHTTPError, WrapperResponseError
from .formats import sniff_bytes
from .resolve import Capture, CaptureResolver
from .store import RawStore
from .timemap import get_timemap
from .urls import parse_target

log = logging.getLogger("warpgeo")

# 閲覧用HTMLラッパーの目印。単に HTML であることは根拠にならない
# （アーカイブされた本物のHTMLページを取りに行く場合があるため）。
_WRAPPER_MARKERS = (b"pywb-frame", b"warp-frame", b"NDL Web Archiving Project")


@dataclass
class FetchResult:
    record: object  # RawRecord（store.py）。循環importを避けるため緩く持つ
    data: bytes
    capture: Capture
    from_cache: bool = False


def looks_like_warp_wrapper(data: bytes) -> bool:
    """WARP の閲覧用HTMLラッパーかどうか。

    HTML であることに加えて WARP 固有の目印があるかで判定する。
    """
    head = data[:4096]
    stripped = head.lstrip()[:512].lower()
    if not (stripped.startswith(b"<!doctype html") or stripped.startswith(b"<html")):
        return False
    return any(marker.lower() in head.lower() for marker in _WRAPPER_MARKERS)


def fetch_raw(
    client: WarpClient,
    url: str,
    timestamp: str | None = None,
    *,
    store: RawStore | None = None,
    resolver: CaptureResolver | None = None,
    force: bool = False,
) -> FetchResult:
    """WARP から生バイトを1本取る。

    Args:
        url: 原URL でも WARP URL でもよい。
        timestamp: 14桁の収集日時。省略時は TimeMap の最新を使う。
        store: 指定すると取得済みは再取得せず、取得結果に来歴を残す。
        resolver: コレクションIDのキャッシュを複数回の取得で共有するために渡す。
        force: キャッシュを無視して取り直す。
    """
    target = parse_target(url)
    original_url = target.original_url
    timestamp = timestamp or target.timestamp

    memento_datetime = ""
    if timestamp is None:
        timemap = get_timemap(client, original_url)
        memento = timemap.latest()
        timestamp = memento.timestamp
        memento_datetime = memento.datetime.isoformat()
        log.debug("収集日時の指定が無いので最新 %s を使う（全%d回）", timestamp, len(timemap))

    if store is not None and not force:
        cached = store.get(original_url, timestamp)
        if cached is not None and store.exists(cached):
            return FetchResult(
                record=cached,
                data=store.read(cached),
                capture=Capture(original_url, cached.warp_collection_id, cached.timestamp),
                from_cache=True,
            )

    resolver = resolver or CaptureResolver(client)
    capture = resolver.resolve(original_url, timestamp)
    response = client.get(capture.raw_url)

    # キャッシュした (ホスト, 日時) → コレクションID が、このURLでは
    # 丸め先が違って外れることがある。そのときだけ単独で引き直す。
    if response.status_code == 404:
        log.debug("404。このURL単独でコレクションIDを引き直す: %s", original_url)
        capture = resolver.resolve(original_url, timestamp, use_cache=False)
        response = client.get(capture.raw_url)

    if response.status_code == 404:
        raise NotArchivedError(f"この収集回には存在しない: {original_url} @ {timestamp}")
    if response.status_code != 200:
        raise WarpHTTPError(response.status_code, capture.raw_url)

    data = response.content
    if looks_like_warp_wrapper(data):
        raise WrapperResponseError(
            f"生データではなく閲覧用HTMLが返った: {capture.raw_url}\n"
            "WARP 側の仕様変更か、コレクションIDの解決を誤っている可能性がある"
        )

    sniffed = sniff_bytes(data)
    if not memento_datetime:
        memento_datetime = _iso_from_timestamp(capture.timestamp)

    if store is None:
        return FetchResult(record=None, data=data, capture=capture)

    record = store.put(
        data,
        original_url=original_url,
        timestamp=capture.timestamp,
        memento_datetime=memento_datetime,
        collection_id=capture.collection_id,
        warp_raw_url=capture.raw_url,
        content_type=response.headers.get("Content-Type", ""),
        sniffed_format=sniffed.key if sniffed else None,
    )
    return FetchResult(record=record, data=data, capture=capture)


def _iso_from_timestamp(timestamp: str) -> str:
    from datetime import datetime

    return (
        datetime.strptime(timestamp, "%Y%m%d%H%M%S")
        .replace(tzinfo=UTC)
        .isoformat(timespec="seconds")
    )
