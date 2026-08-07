"""自前パーサのテスト。

合成した shp / dbf で境界（壊れ方・文字コード・削除レコード）を確かめ、
最後に実データで shp と dbf の件数が一致することまで確かめる。
"""

from __future__ import annotations

import struct

import pytest
from conftest import DATA, make_dbf, make_shp

from warpgeo.archive import unpack
from warpgeo.errors import WarpError
from warpgeo.shapefile import (
    ShapefileError,
    count_records,
    iter_points,
    iter_records,
    read_dbf,
    read_shp_header,
)

# -- shp -----------------------------------------------------------------------


def test_ヘッダからシェープタイプと外接矩形を読む():
    header = read_shp_header(make_shp([(139.0, 35.0), (140.0, 36.0)]))
    assert header.shape_type == 1
    assert header.type_label == "Point"
    assert header.is_point
    assert header.bbox == (139.0, 35.0, 140.0, 36.0)


def test_ファイルコードが違えば読まない():
    """`.shp` という名前の別物を掴まされたときにここで止まる。"""
    with pytest.raises(ShapefileError, match="ファイルコード"):
        read_shp_header(b"\x00" * 100)


def test_短すぎるshpは読まない():
    with pytest.raises(ShapefileError, match="短すぎる"):
        read_shp_header(b"\x00\x00\x27\x0a")


def test_例外はWarpErrorの系統に入る():
    assert issubclass(ShapefileError, WarpError)


def test_レコードを数える():
    data = make_shp([(139.0, 35.0)] * 7)
    assert count_records(data) == 7


def test_可変長のレコードでも数えられる():
    """レコード長はレコードヘッダが持つので、幾何の種類を問わない。"""
    header = make_shp([])[:100]
    body = b""
    for i, extra in enumerate([8, 40, 16], start=1):
        content = struct.pack("<i", 3) + b"\x00" * extra
        body += struct.pack(">ii", i, len(content) // 2) + content
    assert count_records(header + body) == 3


def test_途中で切れたshpは例外にせずそこで止める():
    """アーカイブから掘り出したファイルは平気で途中で切れている。"""
    data = make_shp([(139.0, 35.0)] * 5)
    assert count_records(data[:-10]) == 4


def test_点の座標を読む():
    points = [(139.5, 35.5), (140.5, 36.5)]
    assert list(iter_points(make_shp(points))) == points


def test_点以外の座標は返さない():
    """ポリゴンの中身をポイントとして読むと嘘の座標が出る。返さないのが正しい。"""
    assert list(iter_points(make_shp([(139.0, 35.0)], shape_type=5))) == []


def test_レコードはシェープタイプ付きで返る():
    records = list(iter_records(make_shp([(139.0, 35.0)])))
    assert [(n, t) for n, t, _ in records] == [(1, 1)]


# -- dbf -----------------------------------------------------------------------

FIELDS = [("NAME", "C", 12), ("VALUE", "N", 8)]


def test_フィールド定義と件数を読む():
    table = read_dbf(make_dbf(FIELDS, [["あ", "1.0"], ["い", "2.0"]]))
    assert table.field_names == ("NAME", "VALUE")
    assert table.n_records == 2
    assert table.fields[1].is_numeric


def test_値は文字列のまま返す():
    """0埋めや全角空白が混ざる年代のデータで、解釈は呼び出し側の判断。"""
    table = read_dbf(make_dbf(FIELDS, [["笠原町", "0.00"]]))
    assert list(table.rows()) == [{"NAME": "笠原町", "VALUE": "0.00"}]


def test_削除フラグの立ったレコードは既定で飛ばす():
    dbf = make_dbf(FIELDS, [["あ", "1"], ["い", "2"], ["う", "3"]], deleted={1})
    table = read_dbf(dbf)
    assert [r["NAME"] for r in table.rows()] == ["あ", "う"]
    assert [r["NAME"] for r in table.rows(include_deleted=True)] == ["あ", "い", "う"]
    assert next(r for r in table.rows(include_deleted=True) if r["NAME"] == "い")["_deleted"]


def test_件数がヘッダより少なくても落ちない():
    """ヘッダは2件と言っているが実体は1件、という壊れ方。例外にせず読める分だけ返す。"""
    dbf = make_dbf(FIELDS, [["あ", "1"], ["い", "2"]])
    table = read_dbf(dbf)
    truncated = read_dbf(dbf[: table.header_length + table.record_length])
    assert truncated.n_records == 2
    assert len(list(truncated.rows())) == 1


def test_フィールド定義が無いdbfは読まない():
    with pytest.raises(ShapefileError, match="フィールド定義"):
        read_dbf(b"\x03" + b"\x00" * 3 + struct.pack("<IHH", 0, 33, 1) + b"\x00" * 20 + b"\x0d")


def test_ヘッダ長が不正なdbfは読まない():
    with pytest.raises(ShapefileError, match="ヘッダ長"):
        read_dbf(b"\x03" + b"\x00" * 3 + struct.pack("<IHH", 0, 9999, 1) + b"\x00" * 20)


# -- 文字コード ----------------------------------------------------------------


@pytest.mark.parametrize("codec", ["cp932", "euc_jp", "utf-8"])
def test_属性の文字コードを推定する(codec):
    rows = [["東京都千代田区"], ["神奈川県横浜市"], ["北海道札幌市中央区"]]
    table = read_dbf(make_dbf([("ADR", "C", 30)], rows, encoding=codec))
    assert table.encoding == codec
    assert table.encoding_reason
    assert [r["ADR"] for r in table.rows()] == [r[0] for r in rows]


def test_すべてasciiなら推定しない():
    table = read_dbf(make_dbf([("NAME", "C", 8)], [["tokyo"]], encoding="ascii"))
    assert table.encoding == "ascii"
    assert "ASCII" in table.encoding_reason


def test_指定した文字コードを優先する():
    """`.cpg` がある場合は推定より優先する。"""
    table = read_dbf(make_dbf([("ADR", "C", 20)], [["東京都"]]), encoding="cp932")
    assert table.encoding == "cp932"
    assert table.encoding_reason == "呼び出し側の指定"


# -- 実データ ------------------------------------------------------------------

EXPECTED_POINTS = {"kantou.zip": 11361, "hokkaido.zip": 4373, "c_shikoku.zip": 4243}


@pytest.mark.parametrize(("filename", "n_points"), sorted(EXPECTED_POINTS.items()))
def test_実データのshpとdbfで件数が一致する(filename, n_points):
    members = {m.suffix: m for m in unpack((DATA / filename).read_bytes(), filename)}
    header = read_shp_header(members[".shp"].data)
    table = read_dbf(members[".dbf"].data)

    assert header.type_label == "Point"
    assert count_records(members[".shp"].data) == n_points
    assert table.n_records == n_points
    assert len(list(iter_points(members[".shp"].data))) == n_points


def test_実データの属性はcp932と判定される():
    members = {m.suffix: m for m in unpack((DATA / "kantou.zip").read_bytes(), "kantou.zip")}
    table = read_dbf(members[".dbf"].data)
    assert table.encoding == "cp932"
    assert "S_TKY2JGD" in table.field_names          # 測地系変換済みフラグ
    assert table.column("ADR", limit=1) == ["笠原町"]


def test_実データの外接矩形が日本の範囲に収まる():
    members = {m.suffix: m for m in unpack((DATA / "kantou.zip").read_bytes(), "kantou.zip")}
    min_x, min_y, max_x, max_y = read_shp_header(members[".shp"].data).bbox
    assert min_x > 122.0 and max_x < 154.0
    assert min_y > 20.0 and max_y < 46.0


def test_実データのファイル長が申告どおり():
    """途中で切れていないことの確認。ヘッダは16bitワード単位で長さを持つ。"""
    members = {m.suffix: m for m in unpack((DATA / "kantou.zip").read_bytes(), "kantou.zip")}
    shp = members[".shp"].data
    assert read_shp_header(shp).file_length == len(shp)
