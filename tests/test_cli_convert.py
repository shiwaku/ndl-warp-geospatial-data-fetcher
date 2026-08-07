"""`warpgeo convert` のコマンドライン。

`identify` と同じく **WARP には一切アクセスしない**。
断ったデータセットは標準エラーに必ず出し、終了コードで区別できるようにする。
"""

from __future__ import annotations

import importlib.util
import json

import pytest
from conftest import DATA, make_dbf, make_shp, make_zip

from warpgeo.cli import OFFLINE_COMMANDS, main, parse_epsg
from warpgeo.errors import WarpError
from warpgeo.store import RawStore

KANTOU = DATA / "kantou.zip"
PRJ_JGD2000 = 'GEOGCS["JGD2000",DATUM["Japanese_Geodetic_Datum_2000"]]'


@pytest.fixture
def plain_zip(tmp_path):
    """測地系の根拠が無いシェープファイル。"""
    path = tmp_path / "plain.zip"
    path.write_bytes(make_zip({
        "wells.shp": make_shp([(139.75, 35.68), (139.76, 35.69)]),
        "wells.dbf": make_dbf([("ADR", "C", 12)], [["千代田区"], ["中央区"]]),
    }))
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [("EPSG:4326", 4326), ("epsg:4612", 4612), ("4301", 4301), (" EPSG:2451 ", 2451), (None, None)],
)
def test_座標系の指定を解釈する(text, expected):
    assert parse_epsg(text) == expected


def test_解釈できない座標系は止まる():
    with pytest.raises(WarpError, match="解釈できない"):
        parse_epsg("日本測地系")


def test_変換はオフラインのコマンドに入っている():
    assert "convert" in OFFLINE_COMMANDS


def test_ファイルを変換する(tmp_path, capsys):
    assert main(["convert", str(KANTOU), "-o", str(tmp_path)]) == 0
    out = capsys.readouterr().out

    path = tmp_path / "関東.geojson"
    assert path.exists()
    assert "11,361 地物" in out
    assert "EPSG:4612" in out
    assert "二重変換の禁止" in out
    assert json.loads(path.read_text(encoding="utf-8"))["type"] == "FeatureCollection"


def test_断ったものは標準エラーに出て終了コードが1(plain_zip, tmp_path, capsys):
    """**出力に無いことを「元々無かった」と読ませない。**"""
    assert main(["convert", str(plain_zip), "-o", str(tmp_path / "out")]) == 1
    err = capsys.readouterr().err

    assert "断った wells" in err
    assert "--assume-crs" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(
    importlib.util.find_spec("pyproj") is None, reason="pyproj が無い（[convert] 未導入）"
)
def test_利用者が座標系を明示すれば変換する(plain_zip, tmp_path):
    argv = ["convert", str(plain_zip), "-o", str(tmp_path / "out"),
            "--assume-crs", "EPSG:4301"]
    assert main(argv) == 0

    doc = json.loads((tmp_path / "out" / "wells.geojson").read_text(encoding="utf-8"))
    assert doc["warpgeo"]["crs"]["source_epsg"] == 4301
    assert doc["warpgeo"]["crs"]["transformed"] is True


def test_取得物を対象にすると来歴が成果物に乗る(tmp_path, capsys):
    store = RawStore(tmp_path / "work")
    store.put(
        KANTOU.read_bytes(),
        original_url="http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip",
        timestamp="20090217012940",
        memento_datetime="2009-02-17T01:29:40+00:00",
        collection_id="20090319",
        warp_raw_url="https://warp.ndl.go.jp/20090319/20090217012940id_/http://x/kantou.zip",
    )

    argv = ["--work", str(tmp_path / "work"), "convert", "-o", str(tmp_path / "out")]
    assert main(argv) == 0

    doc = json.loads((tmp_path / "out" / "関東.geojson").read_text(encoding="utf-8"))
    warp = doc["warpgeo"]["warp"]
    assert warp["warp_collection_id"] == "20090319"
    assert warp["timestamp"] == "20090217012940"


def test_対象が無ければ使い方を示して終わる(tmp_path, capsys):
    assert main(["--work", str(tmp_path), "convert", "-o", str(tmp_path / "out")]) == 2
    assert "先に fetch" in capsys.readouterr().err


def test_数値化を選べる(tmp_path):
    path = tmp_path / "wells.zip"
    path.write_bytes(make_zip({
        "wells.shp": make_shp([(139.75, 35.68)]),
        "wells.dbf": make_dbf([("PH", "N", 6)], [["7.50"]]),
        "wells.prj": PRJ_JGD2000.encode("ascii"),
    }))

    assert main(["convert", str(path), "-o", str(tmp_path / "out"), "--numeric"]) == 0
    doc = json.loads((tmp_path / "out" / "wells.geojson").read_text(encoding="utf-8"))
    assert doc["features"][0]["properties"]["PH"] == 7.5


def test_変換の対象外は標準エラーで知らせる(tmp_path, capsys):
    path = tmp_path / "doc.zip"
    path.write_bytes(make_zip({"note.kml": b'<?xml version="1.0"?><kml><Placemark/></kml>'}))

    assert main(["convert", str(path), "-o", str(tmp_path / "out")]) == 0
    assert "対象外 note.kml" in capsys.readouterr().err
