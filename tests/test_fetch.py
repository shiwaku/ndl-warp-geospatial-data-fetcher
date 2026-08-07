"""生データ取得。閲覧用HTMLを掴まされないことが最重要。"""

from __future__ import annotations

import httpx
import pytest
from conftest import (
    COLLECTION_ID,
    ORIGINAL_ZIP,
    TIMESTAMP,
    ZIP_BYTES,
    make_client,
    read_fixture,
    warp_handler,
)

from warpgeo.errors import NotArchivedError, WrapperResponseError
from warpgeo.fetch import fetch_raw, looks_like_warp_wrapper
from warpgeo.resolve import CaptureResolver
from warpgeo.store import RawStore


def test_ラッパーHTMLを見分ける():
    assert looks_like_warp_wrapper(read_fixture("wrapper_kantou.html").encode())


def test_zipはラッパーではない():
    assert not looks_like_warp_wrapper(ZIP_BYTES)


def test_アーカイブされた本物のHTMLはラッパーではない():
    """HTML であることだけを根拠にすると、HTMLページの取得が全部失敗する。"""
    page = b"<!DOCTYPE html><html><body><h1>\xe5\x9c\xb0\xe4\xb8\x8b\xe6\xb0\xb4</h1></body></html>"
    assert not looks_like_warp_wrapper(page)


def test_生バイトを取得できる():
    client = make_client(warp_handler())
    result = fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP)
    assert result.data == ZIP_BYTES
    assert result.capture.collection_id == COLLECTION_ID


def test_ラッパーが返ったら失敗させる():
    """黙って保存すると『HTMLをzipとして保存した壊れたファイル』が静かに混ざる。"""
    client = make_client(warp_handler(raw=read_fixture("wrapper_kantou.html").encode()))
    with pytest.raises(WrapperResponseError):
        fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP)


def test_収集日時を省略するとTimeMapの最新を使う():
    latest = "20110302012512"  # timemap_kantou.link の最後の収集
    log: list[str] = []
    client = make_client(warp_handler(log=log))
    fetch_raw(client, ORIGINAL_ZIP)

    assert any("/collections/timemap/" in u for u in log)
    assert any(f"/web/{latest}/" in u for u in log)


def test_その収集回に無ければNotArchived():
    client = make_client(warp_handler(raw_status=404))
    with pytest.raises(NotArchivedError):
        fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP)


def test_キャッシュしたコレクションIDが外れたら引き直す(tmp_path):
    """WARP は要求日時を最も近い収集へ丸めるため、URLごとに丸め先が違うことがある。"""
    other = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kinki.zip"
    good_collection = "20110415"
    log: list[str] = []
    wrapper = read_fixture("wrapper_kantou.html")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        log.append(url)
        path = url.split("warp.ndl.go.jp", 1)[1]
        if path.startswith("/web/"):
            # kinki だけ別のコレクションに入っている
            if other in path:
                return httpx.Response(200, text=wrapper.replace(COLLECTION_ID, good_collection))
            return httpx.Response(200, text=wrapper)
        if "id_/" in path:
            if path.startswith(f"/{good_collection}/") or other not in path:
                return httpx.Response(200, content=ZIP_BYTES)
            return httpx.Response(404, text="not found")  # 古いIDでは見つからない
        return httpx.Response(404)

    client = make_client(handler)
    resolver = CaptureResolver(client)

    fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, resolver=resolver)
    result = fetch_raw(client, other, TIMESTAMP, resolver=resolver)

    assert result.data == ZIP_BYTES
    assert result.capture.collection_id == good_collection
    assert sum(other in u and "/web/" in u for u in log) == 1


def test_保管すると来歴が残る(tmp_path):
    store = RawStore(tmp_path)
    client = make_client(warp_handler())
    result = fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, store=store)

    record = result.record
    assert record.original_url == ORIGINAL_ZIP
    assert record.warp_collection_id == COLLECTION_ID
    assert record.timestamp == TIMESTAMP
    assert record.warp_raw_url.endswith(f"{TIMESTAMP}id_/{ORIGINAL_ZIP}")
    assert record.memento_datetime.startswith("2009-02-17")
    assert record.sniffed_format == "zip"
    assert record.filename == "kantou.zip"


def test_二度目はWARPを叩かない(tmp_path):
    log: list[str] = []
    store = RawStore(tmp_path)
    client = make_client(warp_handler(log=log))

    fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, store=store)
    count = len(log)
    second = fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, store=store)

    assert second.from_cache
    assert second.data == ZIP_BYTES
    assert len(log) == count


def test_forceならキャッシュを無視する(tmp_path):
    log: list[str] = []
    store = RawStore(tmp_path)
    client = make_client(warp_handler(log=log))

    fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, store=store)
    count = len(log)
    result = fetch_raw(client, ORIGINAL_ZIP, TIMESTAMP, store=store, force=True)

    assert not result.from_cache
    assert len(log) > count
