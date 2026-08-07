"""変換のテスト。

**この層で一番大事なのは、変換してよいと言い切れないものを変換しないこと。**
Layer3 が「測地系は不明」と言ったデータを黙って変換すると、
変換済みのデータを二重変換して北483m・西334mずれたものが世に出る。
"""

from __future__ import annotations

import importlib.util
import json
import struct

import pytest
from conftest import DATA, make_dbf, make_shp, make_zip

from warpgeo.convert import (
    EQUIVALENT_TO_WGS84,
    POSITION_PROPERTY,
    ConvertError,
    ConvertOptions,
    ConvertRefused,
    convert,
    plan_crs,
)
from warpgeo.identify import identify
from warpgeo.shapefile import read_geometry

PRJ_JGD2000 = 'GEOGCS["JGD2000",DATUM["Japanese_Geodetic_Datum_2000"]]'

# 任意依存。**無くても GeoJSON への変換は通る**ことが設計の要なので、
# 有無で分岐するのはここだけに閉じ込める。
#
# pyproj が要るのは「測地系が本当に違う場合の座標変換」だけ。
# JGD2000↔WGS84 は同一視するので、日本の変換済みデータは依存なしで変換できる。
HAS_GEOPANDAS = importlib.util.find_spec("geopandas") is not None
HAS_PYPROJ = importlib.util.find_spec("pyproj") is not None

needs_pyproj = pytest.mark.skipif(not HAS_PYPROJ, reason="pyproj が無い（[convert] 未導入）")


def make_wells_zip(
    *,
    points: list[tuple[float, float]] | None = None,
    rows: list[list[str]] | None = None,
    fields: list[tuple[str, str, int]] | None = None,
    prj: str | None = None,
    stem: str = "wells",
) -> bytes:
    points = points or [(139.75, 35.68), (139.76, 35.69)]
    fields = fields or [("ADR", "C", 12)]
    rows = rows if rows is not None else [["千代田区"], ["中央区"]]
    entries = {f"{stem}.shp": make_shp(points), f"{stem}.dbf": make_dbf(fields, rows)}
    if prj is not None:
        entries[f"{stem}.prj"] = prj.encode("ascii")
    return make_zip(entries)


def read_geojson(path):
    return json.loads(path.read_text(encoding="utf-8"))


# -- 変換してよいかの判断 ------------------------------------------------------


def test_測地系が不明なら変換しない(tmp_path):
    """**この層で一番大事なテスト。** 例外にも無言の除外にもせず、理由付きで断る。"""
    outcome = convert(make_wells_zip(), "wells.zip", tmp_path)

    assert not outcome.results
    assert len(outcome.refused) == 1
    name, reason = outcome.refused[0]
    assert name == "wells"
    assert "483m" in reason
    assert "--assume-crs" in reason           # 上書きの道を必ず示す
    assert not list(tmp_path.iterdir())       # 何も書かない


@needs_pyproj
def test_利用者が明示すれば変換する(tmp_path):
    outcome = convert(
        make_wells_zip(), "wells.zip", tmp_path, options=ConvertOptions(assume_crs=4301)
    )
    result, = outcome.results

    assert result.plan.source_epsg == 4301
    assert result.plan.transform is True
    assert any("利用者の指定" in c for c in result.plan.caveats)


@needs_pyproj
def test_日本測地系からの変換で座標が動く(tmp_path):
    """東京付近で数百メートル。動かないなら変換していない。"""
    outcome = convert(
        make_wells_zip(), "wells.zip", tmp_path, options=ConvertOptions(assume_crs=4301)
    )
    lon, lat = read_geojson(outcome.results[0].path)["features"][0]["geometry"]["coordinates"]

    assert 139.74 < lon < 139.75 and 35.68 < lat < 35.69
    assert abs(lon - 139.75) > 0.002 and abs(lat - 35.68) > 0.002


def test_prjがあれば断らない(tmp_path):
    outcome = convert(make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path)
    result, = outcome.results

    assert not outcome.refused
    assert result.plan.source_epsg == 4612
    assert result.plan.reason == "JGD2000（prj）"


def test_JGD2000とWGS84は同一視して座標を触らない(tmp_path):
    """差はセンチ〜デシメートル級。ここを「変換」にすると pyproj が必須になる。"""
    outcome = convert(make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path)
    result, = outcome.results
    lon, lat = read_geojson(result.path)["features"][0]["geometry"]["coordinates"]

    assert result.plan.transform is False
    assert (lon, lat) == (139.75, 35.68)
    assert any("実用上無視できる" in c for c in result.plan.caveats)
    assert {4326, 4612, 6668} <= EQUIVALENT_TO_WGS84


def test_変換済みフラグの警告が成果物にも残る(tmp_path):
    zip_bytes = make_wells_zip(
        fields=[("ADR", "C", 12), ("S_TKY2JGD", "N", 2)],
        rows=[["千代田区", "0"], ["中央区", "0"]],
    )
    result, = convert(zip_bytes, "wells.zip", tmp_path).results

    assert any("二重変換の禁止" in c for c in result.caveats)
    block = read_geojson(result.path)["warpgeo"]
    assert any("二重変換の禁止" in c for c in block["caveats"])


@needs_pyproj
def test_判定を上書きしたことが記録される(tmp_path):
    outcome = convert(
        make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path,
        options=ConvertOptions(assume_crs=4301),
    )
    caveats = outcome.results[0].plan.caveats

    assert any("EPSG:4612" in c and "上書き" in c for c in caveats)


def test_出力座標系を指定できる(tmp_path):
    outcome = convert(
        make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path,
        options=ConvertOptions(target_epsg=4612),
    )
    assert outcome.results[0].plan.transform is False
    assert outcome.results[0].plan.target_epsg == 4612


def test_座標系が無いデータセットは断る(tmp_path):
    dataset = identify(b"name,value\na,1\n", "table.csv").datasets[0]
    with pytest.raises(ConvertRefused, match="判定できていない"):
        plan_crs(dataset, ConvertOptions())


def test_知らない出力形式は受け付けない(tmp_path):
    with pytest.raises(ConvertError, match="知らない出力形式"):
        convert(make_wells_zip(), "wells.zip", tmp_path, to="shapefile")


# -- 原本の扱い ----------------------------------------------------------------


def test_属性は既定で文字列のまま出す(tmp_path):
    """`0.00` を 0 に直すと、空欄由来の 0 と真の 0 が永久に区別できなくなる。"""
    zip_bytes = make_wells_zip(
        fields=[("ADR", "C", 12), ("PH", "N", 6)],
        rows=[["千代田区", "0.00"], ["中央区", ""]],
        prj=PRJ_JGD2000,
    )
    result, = convert(zip_bytes, "wells.zip", tmp_path).results
    properties = read_geojson(result.path)["features"][0]["properties"]

    assert properties["PH"] == "0.00"
    assert any("数値化していない" in c for c in result.caveats)


def test_明示すれば数値に直す(tmp_path):
    zip_bytes = make_wells_zip(
        fields=[("ADR", "C", 12), ("PH", "N", 6)],
        rows=[["千代田区", "7.50"], ["中央区", ""]],
        prj=PRJ_JGD2000,
    )
    outcome = convert(zip_bytes, "wells.zip", tmp_path, options=ConvertOptions(numeric=True))
    features = read_geojson(outcome.results[0].path)["features"]

    assert features[0]["properties"]["PH"] == 7.5
    assert features[1]["properties"]["PH"] is None      # 空欄は 0 ではなく null


def test_座標の質を補助列にする(tmp_path):
    zip_bytes = make_wells_zip(
        points=[(139.75, 35.68), (139.75, 35.68), (140.0, 36.0)],
        rows=[["千代田区"], ["中央区"], ["港区"]],
        prj=PRJ_JGD2000,
    )
    features = read_geojson(convert(zip_bytes, "w.zip", tmp_path).results[0].path)["features"]

    assert [f["properties"][POSITION_PROPERTY] for f in features] == [
        "fallback", "fallback", "unique",
    ]


def test_補助列は原本の列と区別できる(tmp_path):
    result, = convert(make_wells_zip(prj=PRJ_JGD2000), "w.zip", tmp_path).results
    assert POSITION_PROPERTY.startswith("_")
    assert any("原本には無い" in c for c in result.caveats)


def test_補助列を付けないこともできる(tmp_path):
    outcome = convert(
        make_wells_zip(prj=PRJ_JGD2000), "w.zip", tmp_path,
        options=ConvertOptions(position_quality=False),
    )
    properties = read_geojson(outcome.results[0].path)["features"][0]["properties"]
    assert POSITION_PROPERTY not in properties


def test_原本の問題は成果物の註になる(tmp_path):
    """座標3件・属性1件という食い違いを、変換しても隠さない。"""
    zip_bytes = make_wells_zip(
        points=[(139.75, 35.68), (139.76, 35.69), (139.77, 35.70)],
        rows=[["千代田区"]],
        prj=PRJ_JGD2000,
    )
    result, = convert(zip_bytes, "w.zip", tmp_path).results
    assert any("原本の問題" in c and "一致しない" in c for c in result.caveats)


# -- 来歴 ----------------------------------------------------------------------


def test_geojsonに来歴を埋め込む(tmp_path):
    """アーカイブ由来のデータは出典が命。データと一緒に運べる形で持たせる。"""
    provenance = {
        "original_url": "http://tochi.mlit.go.jp/x/kantou.zip",
        "timestamp": "20090217012940",
        "warp_collection_id": "20090319",
    }
    result, = convert(
        make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path, provenance=provenance
    ).results
    block = read_geojson(result.path)["warpgeo"]

    assert block["warp"] == provenance
    assert block["tool"].startswith("warpgeo ")
    assert block["crs"]["source_epsg"] == 4612
    assert block["dataset"] == "wells"


def test_来歴が無くても道具の情報は残る(tmp_path):
    result, = convert(make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path).results
    block = read_geojson(result.path)["warpgeo"]

    assert "warp" not in block
    assert block["tool_url"].startswith("https://github.com/")


# -- 幾何 ----------------------------------------------------------------------


def make_polygon_record(rings: list[list[tuple[float, float]]]) -> bytes:
    points = [p for ring in rings for p in ring]
    starts, offset = [], 0
    for ring in rings:
        starts.append(offset)
        offset += len(ring)
    return (
        struct.pack("<i", 5) + struct.pack("<4d", 0, 0, 10, 10)
        + struct.pack("<2i", len(rings), len(points))
        + struct.pack(f"<{len(rings)}i", *starts)
        + b"".join(struct.pack("<2d", x, y) for x, y in points)
    )


CLOCKWISE = [(0.0, 0.0), (0.0, 10.0), (10.0, 10.0), (10.0, 0.0), (0.0, 0.0)]
COUNTER = [(2.0, 2.0), (4.0, 2.0), (4.0, 4.0), (2.0, 4.0), (2.0, 2.0)]


def test_ポリゴンの外輪と穴をGeoJSONの向きに直す():
    """シェープファイルは外輪が時計回り、GeoJSON は反時計回り。**逆向き。**"""
    geometry = read_geometry(5, make_polygon_record([CLOCKWISE, COUNTER]))

    assert geometry["type"] == "Polygon"
    assert len(geometry["coordinates"]) == 2          # 外輪 + 穴
    assert geometry["coordinates"][0][:2] == [[0.0, 0.0], [10.0, 0.0]]   # 反転済み


def test_外輪が複数あればMultiPolygonにする():
    far = [(20.0, 20.0), (20.0, 30.0), (30.0, 30.0), (30.0, 20.0), (20.0, 20.0)]
    geometry = read_geometry(5, make_polygon_record([CLOCKWISE, far]))

    assert geometry["type"] == "MultiPolygon"
    assert len(geometry["coordinates"]) == 2


def test_複数パートの線はMultiLineStringにする():
    record = (
        struct.pack("<i", 3) + struct.pack("<4d", 0, 0, 10, 10)
        + struct.pack("<2i", 2, 4) + struct.pack("<2i", 0, 2)
        + b"".join(struct.pack("<2d", x, y) for x, y in
                   [(0.0, 0.0), (1.0, 1.0), (5.0, 5.0), (6.0, 6.0)])
    )
    assert read_geometry(3, record)["type"] == "MultiLineString"


def test_途中で切れたレコードはNoneにして飛ばさない():
    """飛ばすと属性との対応がずれる。ずれた対応は後から直せない。"""
    record = struct.pack("<i", 5) + struct.pack("<4d", 0, 0, 10, 10) + b"\x00" * 4
    assert read_geometry(5, record) is None


def test_未対応の幾何はNoneを返す():
    assert read_geometry(31, struct.pack("<i", 31) + b"\x00" * 64) is None


# -- 任意依存 ------------------------------------------------------------------


@pytest.mark.skipif(not HAS_GEOPANDAS, reason="geopandas が無い")
@pytest.mark.parametrize("fmt", ["fgb", "parquet"])
def test_他形式では来歴を併置ファイルにする(tmp_path, fmt):
    outcome = convert(
        make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path, to=fmt
    )
    result, = outcome.results

    assert result.path.exists() and result.n_features == 2
    assert result.provenance_path is not None and result.provenance_path.exists()
    block = json.loads(result.provenance_path.read_text(encoding="utf-8"))
    assert block["crs"]["target_epsg"] == 4326


@pytest.mark.skipif(not HAS_GEOPANDAS, reason="geopandas が無い")
def test_書き出したFlatGeobufを読み直せる(tmp_path):
    """FlatGeobuf は空間索引の順に並ぶので、**レコード順は保たれない**。"""
    import geopandas as gpd

    result, = convert(make_wells_zip(prj=PRJ_JGD2000), "wells.zip", tmp_path, to="fgb").results
    frame = gpd.read_file(result.path)

    assert len(frame) == 2
    assert frame.crs.to_epsg() == 4326
    assert sorted(frame["ADR"]) == ["中央区", "千代田区"]
    assert any("順序" in c for c in result.caveats)


# -- 実データ ------------------------------------------------------------------

REAL_ZIPS = sorted(p.name for p in DATA.glob("*.zip"))
TOTAL_POINTS = 57_847


def test_実データ8本を変換して57847地物になる(tmp_path):
    total = 0
    for filename in REAL_ZIPS:
        outcome = convert((DATA / filename).read_bytes(), filename, tmp_path)
        result, = outcome.results

        assert not outcome.refused
        assert result.plan.transform is False      # 変換済みなので座標は触らない
        total += result.n_features

    assert total == TOTAL_POINTS
    assert len(list(tmp_path.glob("*.geojson"))) == 8


def test_実データの座標が原本と一致する(tmp_path):
    """変換していないと言う以上、1点も動いていないこと。"""
    from warpgeo.archive import unpack
    from warpgeo.shapefile import iter_points

    result, = convert((DATA / "kantou.zip").read_bytes(), "kantou.zip", tmp_path).results
    features = read_geojson(result.path)["features"]
    members = {m.suffix: m for m in unpack((DATA / "kantou.zip").read_bytes(), "kantou.zip")}
    original = list(iter_points(members[".shp"].data))

    assert len(features) == len(original)
    assert [tuple(f["geometry"]["coordinates"]) for f in features] == original


def test_実データの補助列の内訳が判定と一致する(tmp_path):
    """報告した件数と、実際に付けた印がずれていないこと。"""
    from collections import Counter

    result, = convert((DATA / "kantou.zip").read_bytes(), "kantou.zip", tmp_path).results
    features = read_geojson(result.path)["features"]
    counts = Counter(f["properties"][POSITION_PROPERTY] for f in features)
    quality = result.dataset.quality

    assert counts["unique"] == quality.unique
    assert counts["site"] == quality.site
    assert counts["fallback"] == quality.fallback
