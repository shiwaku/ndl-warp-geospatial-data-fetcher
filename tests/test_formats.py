"""形式レジストリ。発見と素性判定の両方がここを見る。"""

from __future__ import annotations

import pytest

from warpgeo.formats import BY_EXTENSION, FORMATS, classify_url, extension_of, sniff_bytes


@pytest.mark.parametrize(
    "url,text",
    [
        ("http://x.jp/a.kml", ""),
        ("http://x.jp/a.shp", ""),
        ("http://x.jp/a.geojson", ""),
        ("http://x.jp/a.dxf", ""),
        ("http://x.jp/data/kantou.zip", "関東地方のシェープファイル"),
        ("http://x.jp/mesh.lzh", "数値地図メッシュデータ"),
        ("http://x.jp/gis/shape/download.exe", ""),
        ("http://x.jp/wells.csv", "井戸の緯度経度一覧"),
    ],
)
def test_地理空間データらしいURLを拾う(url, text):
    assert classify_url(url, text)


@pytest.mark.parametrize(
    "url,text",
    [
        ("http://x.jp/index.html", "トップページ"),
        ("http://x.jp/about/", "このサイトについて"),
        ("http://x.jp/logo.gif", ""),
        ("http://x.jp/manual.pdf", "利用の手引き"),
    ],
)
def test_関係ないURLは拾わない(url, text):
    assert not classify_url(url, text)


def test_断定できる拡張子のほうがスコアが高い():
    """コンテナは中身を見るまで分からないので、単体では弱い証拠にしかならない。"""
    assert classify_url("http://x.jp/a.kml").score > classify_url("http://x.jp/a.zip").score


def test_リンクテキストの手がかりでコンテナの確度が上がる():
    """コンテナは中身が分からない以上、手がかり無しでも弱い候補としては残す。

    捨てるのは後段でもできるが、拾い損ねたものは後から気づけない。
    `discover` は弱い候補も並べ、`fetch` は既定でスコア2以上に絞る、という分担。
    """
    weak = classify_url("http://x.jp/a.zip", "申請書一式")
    strong = classify_url("http://x.jp/a.zip", "境界データ（シェープファイル）")
    assert weak.score == 1
    assert strong.score > weak.score


@pytest.mark.parametrize(
    "data,expected",
    [
        (b"PK\x03\x04\x14\x00", "zip"),
        (b"\x00\x00\x27\x0a\x00\x00\x00\x00", "shapefile"),
        (b"..-lh5-", "lzh"),
        (b"II*\x00", "geotiff"),
        (b"PMTiles\x03", "pmtiles"),
        (b"\x1f\x8b\x08", "gzip"),
        (b"PAR1", "geoparquet"),
    ],
)
def test_マジックバイトから形式を当てる(data, expected):
    fmt = sniff_bytes(data)
    assert fmt is not None and fmt.key == expected


def test_KMZはzipと区別しない():
    """中身が zip なので、マジックだけでは KMZ と断定できない。嘘をつくよりは zip と言う。"""
    assert sniff_bytes(b"PK\x03\x04").key == "zip"
    assert BY_EXTENSION[".kmz"].key == "kmz"


def test_テキストをdbfと誤判定しない():
    """dbf の先頭1バイト 0x30 は ASCII の '0'。1バイトのマジックは使わない。"""
    assert sniff_bytes(b"0,1,2\n3,4,5\n") is None


def test_判定できなければNone():
    assert sniff_bytes(b"\xff\xfe\xfd\xfc") is None


def test_拡張子の取り出し():
    assert extension_of("http://x.jp/a/b.SHP?v=1#frag") == ".shp"
    assert extension_of("http://x.jp/a/b") == ""
    assert extension_of("http://x.jp/") == ""


def test_レジストリのキーが重複していない():
    keys = [f.key for f in FORMATS]
    assert len(keys) == len(set(keys))
