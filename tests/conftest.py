"""テスト共通の道具。

**CI から WARP を叩かない。** 公開リポジトリのCIがアーカイブ機関に定期アクセスするのは
避けたい事態そのものなので、ネットワークを伴うテストは記録済み応答（fixtures）と
`httpx.MockTransport` で回す。実際のWARPへの疎通確認は `-m live` を明示したときだけ。
"""

from __future__ import annotations

import io
import struct
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

FIXTURES = Path(__file__).parent / "fixtures"
DATA = Path(__file__).parent / "data" / "groundwater2003"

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


# -- 合成データの組み立て ------------------------------------------------------
#
# Layer3（展開・素性判定）のテストは、実データでは再現できない壊れ方
# （途中で切れた shp、削除フラグ、入れ子の書庫）を確かめる必要がある。
# その材料をここに集約する。


class Cp932ZipInfo(zipfile.ZipInfo):
    """UTF-8 フラグを立てず cp932 のバイト列を名前に書く ZipInfo。

    当時の Windows 製ツールが作った zip はこうなっている。`zipfile` の公開APIは
    非ASCIIの名前を必ず UTF-8＋フラグで書くので、実物と同じバイト並びを作るには
    ここを差し替えるしかない。**実データの壊れ方を合成で再現するための細工。**
    """

    def _encodeFilenameFlags(self):  # noqa: N802 - zipfile 側の名前に合わせる
        return self.filename.encode("cp932"), 0


def make_zip(entries: dict[str, bytes], *, cp932_names: bool = False) -> bytes:
    """`cp932_names=True` で当時の Windows 製ツールと同じ書き方を再現する。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            if cp932_names:
                info = Cp932ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, data)
            else:
                zf.writestr(name, data)
    return buf.getvalue()


def make_shp(points: list[tuple[float, float]], shape_type: int = 1) -> bytes:
    """点シェープファイルを組み立てる。ヘッダの長さも実物と同じく整合させる。"""
    body = b""
    for i, (x, y) in enumerate(points, start=1):
        content = struct.pack("<i", shape_type) + struct.pack("<2d", x, y)
        body += struct.pack(">ii", i, len(content) // 2) + content

    xs = [p[0] for p in points] or [0.0]
    ys = [p[1] for p in points] or [0.0]
    header = (
        struct.pack(">i", 9994) + b"\x00" * 20
        + struct.pack(">i", (100 + len(body)) // 2)
        + struct.pack("<ii", 1000, shape_type)
        + struct.pack("<4d", min(xs), min(ys), max(xs), max(ys))
        + b"\x00" * 32
    )
    return header + body


def make_dbf(
    fields: list[tuple[str, str, int]],
    rows: list[list[str]],
    *,
    encoding: str = "cp932",
    deleted: frozenset[int] | set[int] = frozenset(),
) -> bytes:
    """dBASE III+ の dbf を組み立てる。`deleted` に入れた行番号に削除フラグを立てる。"""
    header_length = 32 + 32 * len(fields) + 1
    record_length = 1 + sum(size for _, _, size in fields)
    header = (
        b"\x03" + bytes([26, 8, 7])
        + struct.pack("<IHH", len(rows), header_length, record_length)
        + b"\x00" * 20
    )
    for name, ftype, size in fields:
        header += (
            name.encode("ascii").ljust(11, b"\x00")
            + ftype.encode("ascii") + b"\x00" * 4
            + bytes([size, 0]) + b"\x00" * 14
        )
    header += b"\x0d"

    body = b""
    for i, row in enumerate(rows):
        body += b"*" if i in deleted else b" "
        for (_, _, size), value in zip(fields, row, strict=True):
            body += value.encode(encoding).ljust(size, b" ")[:size]
    return header + body + b"\x1a"
