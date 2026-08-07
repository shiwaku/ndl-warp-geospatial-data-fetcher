"""実際に WARP を叩く疎通確認。

**既定では実行しない。** 公開リポジトリのCIがアーカイブ機関に定期アクセスするのは
避けたい事態そのもの。実行するときは明示的に:

    pytest -m live

対象は先行事例で実績のある1本だけに絞ってある
（https://github.com/shiwaku/mlit-groundwater-well-registry）。
WARP 側の仕様が変わっていないかを人手で確かめるための test であって、
自動化して回すためのものではない。
"""

from __future__ import annotations

import pytest

from warpgeo.client import WarpClient
from warpgeo.fetch import fetch_raw
from warpgeo.resolve import CaptureResolver
from warpgeo.timemap import get_timemap

# 2003年版・地下水データベース（深井戸）の地域別シェープファイル。
# 配布元 tochi.mlit.go.jp は消滅しており、WARP にしか残っていない。
ORIGINAL = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip"
KNOWN_COLLECTION = "20090319"
KNOWN_TIMESTAMP = "20090217012940"
KNOWN_SIZE = 859109

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def client():
    with WarpClient() as c:
        yield c


def test_timemapが取れる(client):
    timemap = get_timemap(client, ORIGINAL)
    assert len(timemap) >= 14
    assert any(m.timestamp == KNOWN_TIMESTAMP for m in timemap)


def test_コレクションIDを解決できる(client):
    capture = CaptureResolver(client).resolve(ORIGINAL, KNOWN_TIMESTAMP)
    assert capture.collection_id == KNOWN_COLLECTION
    assert capture.timestamp == KNOWN_TIMESTAMP


def test_生のzipが取れる(client):
    result = fetch_raw(client, ORIGINAL, KNOWN_TIMESTAMP)
    assert result.data[:4] == b"PK\x03\x04"
    assert len(result.data) == KNOWN_SIZE
