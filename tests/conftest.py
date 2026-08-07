"""テスト共通の道具。

**CI から WARP を叩かない。** 公開リポジトリのCIがアーカイブ機関に定期アクセスするのは
避けたい事態そのものなので、ネットワークを伴うテストは記録済み応答（fixtures）と
`httpx.MockTransport` で回す。実際のWARPへの疎通確認は `-m live` を明示したときだけ。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

FIXTURES = Path(__file__).parent / "fixtures"

# 実物の値。fixtures はこの組み合わせを 2026-08-07 に記録したもの。
ORIGINAL_ZIP = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip"
COLLECTION_ID = "20090319"
TIMESTAMP = "20090217012940"
ZIP_BYTES = b"PK\x03\x04\x14\x00\x00\x00" + b"\x00" * 64


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def make_client(handler: Callable[[httpx.Request], httpx.Response], **kwargs):
    """レート制限を切ったモック用クライアント。"""
    from warpgeo.client import WarpClient

    kwargs.setdefault("rate", 0)
    return WarpClient(transport=httpx.MockTransport(handler), **kwargs)


def warp_handler(
    *,
    wrapper: str | None = None,
    raw: bytes = ZIP_BYTES,
    timemap: str | None = None,
    raw_status: int = 200,
    log: list[str] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """WARP の3種類のエンドポイントを模したハンドラを作る。"""
    wrapper = wrapper if wrapper is not None else read_fixture("wrapper_kantou.html")
    timemap = timemap if timemap is not None else read_fixture("timemap_kantou.link")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if log is not None:
            log.append(url)
        path = url.split("warp.ndl.go.jp", 1)[1]

        if path.startswith("/collections/timemap/"):
            return httpx.Response(200, text=timemap,
                                  headers={"Content-Type": "application/link-format"})
        if path.startswith("/web/"):
            return httpx.Response(200, text=wrapper, headers={"Content-Type": "text/html"})
        if "id_/" in path:
            if raw_status != 200:
                return httpx.Response(raw_status, text="not found")
            return httpx.Response(200, content=raw, headers={"Content-Type": "application/zip"})
        return httpx.Response(404, text="unexpected")

    return handler
