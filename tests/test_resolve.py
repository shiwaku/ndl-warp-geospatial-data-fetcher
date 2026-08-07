"""コレクションIDの解決。ここが壊れると生データが一切取れなくなる。"""

from __future__ import annotations

import pytest
from conftest import COLLECTION_ID, ORIGINAL_ZIP, TIMESTAMP, make_client, read_fixture, warp_handler

from warpgeo.errors import CollectionIdNotFoundError
from warpgeo.resolve import CaptureResolver, extract_collection_id


def test_実物の閲覧用HTMLからIDを抜ける():
    html = read_fixture("wrapper_kantou.html")
    assert extract_collection_id(html) == (COLLECTION_ID, TIMESTAMP)


def test_iframeが無くても本文中のアーカイブパスから拾う():
    """WARP 側のHTML構造が変わった場合の保険。"""
    html = (
        '<html><body><a href="/20090319/20090217012940/http://x.jp/a.zip">元のページ</a>'
        "</body></html>"
    )
    assert extract_collection_id(html) == ("20090319", "20090217012940")


def test_手がかりが無ければNone():
    assert extract_collection_id("<html><body>なにもない</body></html>") is None


def test_解決してキャプチャを組み立てる():
    client = make_client(warp_handler())
    capture = CaptureResolver(client).resolve(ORIGINAL_ZIP, TIMESTAMP)
    assert capture.collection_id == COLLECTION_ID
    assert capture.timestamp == TIMESTAMP
    assert capture.raw_url == (
        f"https://warp.ndl.go.jp/{COLLECTION_ID}/{TIMESTAMP}id_/{ORIGINAL_ZIP}"
    )


def test_同一ホストの2本目はHTMLを取りに行かない():
    """コレクションIDは (サイト, 収集回) 単位。ここのキャッシュでリクエスト数がほぼ半減する。"""
    log: list[str] = []
    client = make_client(warp_handler(log=log))
    resolver = CaptureResolver(client)

    resolver.resolve(ORIGINAL_ZIP, TIMESTAMP)
    wrapper_requests = sum("/web/" in u for u in log)

    resolver.resolve("http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kinki.zip", TIMESTAMP)
    assert sum("/web/" in u for u in log) == wrapper_requests
    assert resolver.requests_saved == 1


def test_キャッシュを無効にすれば引き直す():
    log: list[str] = []
    client = make_client(warp_handler(log=log))
    resolver = CaptureResolver(client)

    resolver.resolve(ORIGINAL_ZIP, TIMESTAMP)
    resolver.resolve(ORIGINAL_ZIP, TIMESTAMP, use_cache=False)
    assert sum("/web/" in u for u in log) == 2


def test_IDが取れなければ例外():
    client = make_client(warp_handler(wrapper="<html><body>なにもない</body></html>"))
    with pytest.raises(CollectionIdNotFoundError):
        CaptureResolver(client).resolve(ORIGINAL_ZIP, TIMESTAMP)
