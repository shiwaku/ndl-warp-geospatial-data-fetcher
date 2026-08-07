"""素性判定のテスト。

**この層で一番大事なのは「判らないことを判ったことにしない」**こと。
測地系が確定できないときに `may_convert` が False になるかを、まず確かめる。
ここが緩むと、下流が変換済みのデータを二重変換して静かに数百メートルずれる。
"""

from __future__ import annotations

import functools
import json

import pytest
from conftest import DATA, make_dbf, make_shp, make_zip

from warpgeo.identify import (
    Options,
    column_notes,
    coordinate_quality,
    determine_crs,
    identify,
    infer_kind_from_bbox,
    parse_prj,
)
from warpgeo.shapefile import read_dbf

PRJ_JGD2000 = (
    'GEOGCS["JGD2000",DATUM["Japanese_Geodetic_Datum_2000",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]]'
)
PRJ_TOKYO = (
    'GEOGCS["Tokyo",DATUM["Tokyo",SPHEROID["Bessel_1841",6377397.155,299.1528128]],'
    'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
)
PRJ_PLANE = (
    'PROJCS["JGD2000 / Japan Plane Rectangular CS IX",'
    'GEOGCS["JGD2000",DATUM["Japanese_Geodetic_Datum_2000"]],'
    'PROJECTION["Transverse_Mercator"],AUTHORITY["EPSG","2451"]]'
)

TOKYO_POINTS = [(139.75, 35.68), (139.76, 35.69)]


def make_shapefile_zip(
    *,
    points: list[tuple[float, float]] | None = None,
    fields: list[tuple[str, str, int]] | None = None,
    rows: list[list[str]] | None = None,
    prj: str | None = None,
    cpg: str | None = None,
    stem: str = "関東",
) -> bytes:
    points = TOKYO_POINTS if points is None else points
    fields = fields or [("ADR", "C", 12)]
    rows = rows if rows is not None else [["千代田区"], ["中央区"]]
    entries = {
        f"{stem}.shp": make_shp(points),
        f"{stem}.dbf": make_dbf(fields, rows),
        f"{stem}.shx": b"\x00" * 100,
    }
    if prj is not None:
        entries[f"{stem}.prj"] = prj.encode("ascii")
    if cpg is not None:
        entries[f"{stem}.cpg"] = cpg.encode("cp932")
    return make_zip(entries, cp932_names=True)


# -- 座標参照系 ----------------------------------------------------------------


def test_根拠が無ければ測地系は不明で変換を禁じる():
    """**この層で一番大事なテスト。**

    日本の経緯度は日本測地系でも JGD2000 でも同じレンジに収まる。
    座標値からは区別できないのだから、区別できたことにしてはいけない。
    """
    crs = determine_crs((139.0, 35.0, 140.0, 36.0))

    assert crs.kind == "geographic"
    assert crs.datum == "不明"
    assert crs.may_convert is False
    assert crs.datum_shift == "不明のため禁止"
    assert "483m" in crs.warning              # 先行事例で実測されたズレ


def test_prjがあれば測地系を確定する():
    crs = determine_crs((139.0, 35.0, 140.0, 36.0), prj_text=PRJ_JGD2000)
    assert (crs.datum, crs.epsg, crs.source) == ("JGD2000", 4612, "prj")
    assert crs.datum_shift == "不要"
    assert crs.may_convert is True


def test_日本測地系なら変換が必要と言う():
    crs = determine_crs((139.0, 35.0, 140.0, 36.0), prj_text=PRJ_TOKYO)
    assert crs.datum == "Tokyo"
    assert crs.datum_shift == "必要"
    assert crs.may_convert is True


def test_投影座標系はprjのEPSGを採る():
    crs = determine_crs((-20000.0, 100.0, 20000.0, 50000.0), prj_text=PRJ_PLANE)
    assert crs.kind == "projected"
    assert crs.epsg == 2451
    assert crs.datum == "JGD2000"


def test_変換済みフラグ列があれば変換済みと判る():
    """prj が無くても「既に変換されている」と言い切れる数少ない根拠。"""
    crs = determine_crs((139.0, 35.0, 140.0, 36.0), field_names=("ADR", "S_TKY2JGD"))

    assert crs.datum == "JGD2000"
    assert crs.source == "変換済みフラグ列"
    assert crs.may_convert is True
    assert "二重変換の禁止" in crs.warning


def test_フラグ列よりprjを優先する():
    """宣言が2つあるなら prj のほうが強い。"""
    crs = determine_crs(
        (139.0, 35.0, 140.0, 36.0), prj_text=PRJ_TOKYO, field_names=("S_TKY2JGD",)
    )
    assert (crs.datum, crs.source) == ("Tokyo", "prj")


@pytest.mark.parametrize(
    ("bbox", "expected"),
    [
        ((139.0, 35.0, 140.0, 36.0), "geographic"),
        ((-5.0, -20.0, 3.0, 12.0), "geographic"),          # 日本の外だが経緯度
        ((-20000.0, 100.0, 20000.0, 50000.0), "projected"),  # 平面直角座標系
        ((15500000.0, 4200000.0, 15600000.0, 4300000.0), "unknown"),  # Webメルカトル等
    ],
)
def test_座標値のレンジから種別を見当付ける(bbox, expected):
    assert infer_kind_from_bbox(bbox)[0] == expected


def test_日本の範囲内かどうかを根拠に書く():
    assert "日本の範囲内" in infer_kind_from_bbox((139.0, 35.0, 140.0, 36.0))[1]
    assert "日本の範囲内" not in infer_kind_from_bbox((-5.0, -20.0, 3.0, 12.0))[1]


def test_prjから測地系とEPSGを取り出す():
    assert parse_prj(PRJ_JGD2000)[0:3] == ("JGD2000", 4612, "geographic")
    assert parse_prj("なにも書いていない")[0] == "不明"


# -- 座標の品質 ----------------------------------------------------------------


def test_同一座標に別の地名が積まれていれば代表点と見なす():
    """実位置が無い行に市区町村の代表点を入れてある、という当時よくある形。"""
    points = [(139.0, 35.0), (139.0, 35.0), (140.0, 36.0)]
    rows = [{"ADR": "千代田区"}, {"ADR": "中央区"}, {"ADR": "港区"}]
    quality = coordinate_quality(points, rows, ("ADR",))

    assert (quality.unique, quality.site, quality.fallback) == (1, 0, 2)
    assert quality.largest_cluster == 2
    assert quality.fallback_ratio == pytest.approx(2 / 3)


def test_同一座標で地名も同じなら代表点とは言わない():
    """同じ敷地に複数の井戸がある、という正当な重なりがある。"""
    points = [(139.0, 35.0), (139.0, 35.0)]
    rows = [{"ADR": "千代田区"}, {"ADR": "千代田区"}]
    quality = coordinate_quality(points, rows, ("ADR",))

    assert (quality.unique, quality.site, quality.fallback) == (0, 2, 0)


def test_地名の列が無ければ代表点かどうか言えない():
    """「言えない」を「無い」と書かない。label_columns が空なのが下流への合図。"""
    points = [(139.0, 35.0), (139.0, 35.0)]
    rows = [{"X": "1"}, {"X": "2"}]
    quality = coordinate_quality(points, rows, ("X",))

    assert quality.label_columns == ()
    assert (quality.fallback, quality.site) == (0, 2)


# -- 列の欠陥 ------------------------------------------------------------------


def test_数値列の0埋めを数える():
    fields = [("PH", "N", 6)]
    rows = [["0.00"], ["0.00"], ["0.00"], ["7.50"]]
    table = read_dbf(make_dbf(fields, rows))
    notes = column_notes(list(table.rows()), table)

    assert [(n.column, n.kind) for n in notes] == [("PH", "zero-filled")]
    assert notes[0].ratio == pytest.approx(0.75)


def test_数値列への非数値の混入を印にする():
    """`TEMP` に水温と地質柱状図が混在する、という実データの壊れ方。"""
    table = read_dbf(make_dbf([("TEMP", "N", 10)], [["16.0"], ["砂礫層"], ["18.0"]]))
    notes = [n for n in column_notes(list(table.rows()), table) if n.kind == "mixed"]

    assert notes and "砂礫層" in notes[0].detail


def test_ほぼ全部を全部と言わない():
    """丸めて 100% と出すと、例外が数件あることが見えなくなる。"""
    rows = [["0"]] * 2000 + [["1.5"]]
    table = read_dbf(make_dbf([("Q", "N", 6)], rows))
    note = column_notes(list(table.rows()), table)[0]

    assert ">99.9%" in note.detail
    assert note.ratio < 1.0


def test_文字列列の空欄も印にする():
    table = read_dbf(make_dbf([("ADR", "C", 10)], [["千代田区"], [""], [""]]))
    notes = column_notes(list(table.rows()), table)
    assert [(n.column, n.kind) for n in notes] == [("ADR", "blank")]


# -- データセットの組み立て ----------------------------------------------------


def test_shpとdbfとshxを1つのデータセットにまとめる():
    result = identify(make_shapefile_zip(), "kantou.zip")
    dataset, = result.datasets

    assert dataset.name == "関東"
    assert dataset.format == "shapefile"
    assert dataset.geometry == "Point"
    assert dataset.n_features == 2
    assert len(dataset.paths) == 3
    assert not result.others


def test_prjが無ければ註として残す():
    dataset, = identify(make_shapefile_zip(), "kantou.zip").datasets
    assert any("prj が無い" in c for c in dataset.caveats)
    assert dataset.crs.may_convert is False


def test_cpgがあれば推定より優先する():
    zip_bytes = make_shapefile_zip(rows=[["千代田区"], ["中央区"]], cpg="SJIS")
    dataset, = identify(zip_bytes, "kantou.zip").datasets
    assert dataset.encoding == "cp932"
    assert dataset.encoding_reason == "呼び出し側の指定"


def test_読めないcpgは問題として残す():
    dataset, = identify(make_shapefile_zip(cpg="なにこれ"), "kantou.zip").datasets
    assert any("cpg" in p for p in dataset.problems)


def test_座標と属性の件数が合わなければ問題として残す():
    """**黙って少ないほうに合わせない。** 合わないこと自体が情報。"""
    zip_bytes = make_shapefile_zip(
        points=[(139.0, 35.0), (139.1, 35.1), (139.2, 35.2)],
        rows=[["千代田区"]],
    )
    dataset, = identify(zip_bytes, "kantou.zip").datasets
    assert any("一致しない" in p for p in dataset.problems)


def test_途中で切れたshpを問題として残す():
    entries = {"関東.shp": make_shp(TOKYO_POINTS)[:-16], "関東.dbf": make_dbf([("A", "C", 2)], [])}
    dataset, = identify(make_zip(entries), "broken.zip").datasets
    assert any("途中で切れている" in p for p in dataset.problems)


def test_dbfが無いシェープファイルも読む():
    dataset, = identify(make_zip({"a.shp": make_shp(TOKYO_POINTS)}), "x.zip").datasets
    assert dataset.n_features == 2
    assert any("dbf が無い" in p for p in dataset.problems)


def test_展開できなかったものは判定結果にも残る():
    result = identify(make_zip({"inner.zip": b"PK\x03\x04" + b"\x00" * 32}), "x.zip")
    assert result.failures
    assert not result.datasets


def test_地理空間データでないものはothersに落とす():
    result = identify(make_zip({"readme.pdf": b"%PDF-1.4\n" + b"\x00" * 32}), "x.zip")
    assert not result.datasets
    assert [o.format for o in result.others] == ["pdf"]


def test_大きすぎるデータは標本として扱いその旨を残す():
    points = [(139.0 + i / 1000, 35.0) for i in range(50)]
    rows = [[f"町{i}"] for i in range(50)]
    zip_bytes = make_shapefile_zip(points=points, rows=rows)
    dataset, = identify(zip_bytes, "x.zip", options=Options(max_rows=10)).datasets

    assert dataset.quality.sampled is True
    assert dataset.quality.n == 10


# -- 単独ファイルの形式 --------------------------------------------------------


def test_geojsonを読む():
    doc = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"name": "井戸"},
             "geometry": {"type": "Point", "coordinates": [139.75, 35.68]}},
        ],
    }
    dataset, = identify(json.dumps(doc).encode("utf-8"), "wells.geojson").datasets

    assert dataset.format == "geojson"
    assert dataset.n_features == 1
    assert dataset.bbox == (139.75, 35.68, 139.75, 35.68)
    assert dataset.crs.epsg == 4326
    assert dataset.fields == ("name",)


def test_壊れたgeojsonは問題として残す():
    dataset, = identify(b'{"type": "FeatureColl', "broken.geojson").datasets
    assert dataset.problems and "JSON" in dataset.problems[0]


def test_kmlを読む():
    kml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        "<Placemark><name>井戸</name></Placemark>"
        "<Placemark><name>観測所</name></Placemark>"
        "</Document></kml>"
    )
    dataset, = identify(kml.encode("utf-8"), "wells.kml").datasets

    assert dataset.format == "kml"
    assert dataset.n_features == 2
    assert dataset.crs.epsg == 4326


def test_gmlのsrsNameからEPSGを取る():
    gml = (
        '<?xml version="1.0" encoding="Shift_JIS"?>'
        '<FeatureCollection srsName="EPSG:4612">'
        "<gml:featureMember/><gml:featureMember/></FeatureCollection>"
    )
    dataset, = identify(gml.encode("cp932"), "data.gml").datasets

    assert dataset.crs.epsg == 4612
    assert dataset.crs.datum == "JGD2000"
    assert dataset.n_features == 2


def test_csvの緯度経度列を見つける():
    csv_text = "名称,緯度,経度\n井戸A,35.68,139.75\n井戸B,35.69,139.76\n"
    dataset, = identify(csv_text.encode("cp932"), "wells.csv").datasets

    assert dataset.format == "csv"
    assert dataset.n_features == 2
    assert dataset.bbox == (139.75, 35.68, 139.76, 35.69)
    assert dataset.encoding == "cp932"
    # 座標があっても測地系は判らない。ここでも決めつけない。
    assert dataset.crs.may_convert is False


def test_緯度経度列が無いcsvは問題として残す():
    dataset, = identify(b"name,value\na,1\nb,2\n", "table.csv").datasets
    assert dataset.problems and "緯度経度" in dataset.problems[0]


def test_区切りの無いテキストは表として扱わない():
    text = "このデータについて\n\n国土交通省が作成したものです\n"
    result = identify(text.encode("cp932"), "readme.txt")
    assert not result.datasets
    assert [o.path for o in result.others] == ["readme.txt"]


# -- 実データ ------------------------------------------------------------------

REAL_ZIPS = sorted(p.name for p in DATA.glob("*.zip"))
TOTAL_POINTS = 57_847          # 先行事例（mlit-groundwater-well-registry）の記載値

# 本ツールの判定基準（同一座標に別の地名が積まれている行）で数えた値。
# 先行事例は 27.8%（16,081行）と報告しているが、判定基準が同一とは限らないため
# ここは**この道具の出力の回帰**として固定する。
EXPECTED_QUALITY = {"unique": 36_415, "site": 5_863, "fallback": 15_569}


@functools.cache
def real(filename: str):
    """実データの判定は 5.8万点ぶん走る。テストごとに繰り返さない。"""
    return identify((DATA / filename).read_bytes(), filename)


@pytest.mark.parametrize("filename", REAL_ZIPS)
def test_実データのzipから素性が確定する(filename):
    result = real(filename)
    dataset, = result.datasets

    assert not result.failures
    assert not result.others
    assert dataset.geometry == "Point"
    assert dataset.encoding == "cp932"
    assert not dataset.problems               # 原本は壊れていない
    assert "S_TKY2JGD" in dataset.fields


@pytest.mark.parametrize("filename", REAL_ZIPS)
def test_実データは変換済みと判定され二重変換を戒める(filename):
    """ここが壊れると、下流が再変換して北483m・西334mずれる。"""
    dataset, = real(filename).datasets
    crs = dataset.crs

    assert (crs.kind, crs.datum, crs.epsg) == ("geographic", "JGD2000", 4612)
    assert crs.source == "変換済みフラグ列"
    assert crs.datum_shift == "不要"
    assert "二重変換の禁止" in crs.warning


def test_実データ8本の合計が57847点():
    total = 0
    quality = {"unique": 0, "site": 0, "fallback": 0}
    for filename in REAL_ZIPS:
        dataset, = real(filename).datasets
        total += dataset.n_features
        quality["unique"] += dataset.quality.unique
        quality["site"] += dataset.quality.site
        quality["fallback"] += dataset.quality.fallback

    assert total == TOTAL_POINTS
    assert quality == EXPECTED_QUALITY
    assert sum(quality.values()) == TOTAL_POINTS


def test_実データの座標品質は住所3列で判定される():
    dataset, = real("kantou.zip").datasets
    assert dataset.quality.label_columns == ("PREF", "CITY", "ADR")


def test_実データの0埋め列が印になる():
    """PH の多くが 0。平均を取れば当然おかしくなる。"""
    dataset, = real("kantou.zip").datasets
    zero_filled = {n.column for n in dataset.notes if n.kind == "zero-filled"}
    assert {"PH", "FE", "CL"} <= zero_filled


def test_判定結果はjsonにできる():
    """来歴と一緒に jsonl へ書けることが最終的な出口。"""
    result = real("kantou.zip")
    payload = json.loads(json.dumps(result.to_dict(), ensure_ascii=False))

    assert payload["source"] == "kantou.zip"
    assert payload["datasets"][0]["crs"]["may_convert"] is True
    assert payload["datasets"][0]["quality"]["fallback_ratio"] > 0
