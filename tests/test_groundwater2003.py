"""実データによる回帰テスト（地下水データベース2003年版）。

`tests/data/groundwater2003/` に置いた**実物のシェープファイル8本**を使う。
ネットワークには繋がない。

合成した fixture では見つからない類の壊れ方を捕まえるためにある。
zip 内のファイル名が cp932 だったり、点シェープファイルのレコードが28バイト固定長
だったりといった性質は、実データでしか確かめられない。
Layer3（素性判定）を実装するときの土台にもなる。

WARP から取り直したい場合は `python tests/data/groundwater2003/fetch.py`。
"""

from __future__ import annotations

import hashlib
import json
import struct
import zipfile
from pathlib import Path

import pytest

from warpgeo.formats import sniff_bytes

DATA = Path(__file__).parent / "data" / "groundwater2003"
EXPECTED = [json.loads(line) for line in (DATA / "expected.jsonl").read_text(
    encoding="utf-8").splitlines() if line.strip()]

TOTAL_POINTS = 57_847  # 先行事例（mlit-groundwater-well-registry）の記載値
IDS = [r["filename"] for r in EXPECTED]


def decode_cp932_name(name: str) -> str:
    """zip のヘッダに cp932 のまま入っているファイル名を復元する。"""
    try:
        return name.encode("cp437").decode("cp932")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_取得したままのバイト列が保たれている(record):
    data = (DATA / record["filename"]).read_bytes()
    assert len(data) == record["size"]
    assert hashlib.sha256(data).hexdigest() == record["sha256"]


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_zipとして判定できる(record):
    data = (DATA / record["filename"]).read_bytes()
    fmt = sniff_bytes(data)
    assert fmt is not None and fmt.key == "zip"


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_内部のファイル名がcp932で復元できる(record):
    """`関東.shp` などが cp437 として格納されている。復元しないと開けない。"""
    z = zipfile.ZipFile(DATA / record["filename"])
    names = sorted(decode_cp932_name(i.filename) for i in z.infolist())
    assert names == record["members"]
    assert any(n.endswith(".shp") for n in names)


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_点シェープファイルとして読める(record):
    z = zipfile.ZipFile(DATA / record["filename"])
    shp = z.read(next(i for i in z.infolist() if i.filename.lower().endswith(".shp")))

    assert struct.unpack(">i", shp[0:4])[0] == 9994          # ファイルコード
    assert struct.unpack("<i", shp[32:36])[0] == 1           # シェープタイプ = ポイント
    assert (len(shp) - 100) % 28 == 0                        # レコードは28バイト固定長
    assert (len(shp) - 100) // 28 == record["n_points"]


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_属性の件数が座標の件数と一致する(record):
    z = zipfile.ZipFile(DATA / record["filename"])
    dbf = z.read(next(i for i in z.infolist() if i.filename.lower().endswith(".dbf")))
    n_records = struct.unpack("<I", dbf[4:8])[0]
    assert n_records == record["n_points"]


@pytest.mark.parametrize("record", EXPECTED, ids=IDS)
def test_座標が日本の範囲に収まる(record):
    """JGD2000 へ変換済みの経緯度。ここを外すなら座標系の解釈を誤っている。"""
    z = zipfile.ZipFile(DATA / record["filename"])
    shp = z.read(next(i for i in z.infolist() if i.filename.lower().endswith(".shp")))
    min_x, min_y, max_x, max_y = struct.unpack("<4d", shp[36:68])

    assert min_x > 122.0 and max_x < 154.0   # 与那国島 〜 南鳥島
    assert min_y > 20.0 and max_y < 46.0     # 沖ノ鳥島 〜 択捉島


def test_変換済みフラグを持っている():
    """`S_TKY2JGD` 列があるので日本測地系→JGD2000 は済んでいる。二重変換の禁止。"""
    z = zipfile.ZipFile(DATA / "kantou.zip")
    dbf = z.read(next(i for i in z.infolist() if i.filename.lower().endswith(".dbf")))
    header_len = struct.unpack("<H", dbf[8:10])[0]

    fields = []
    for offset in range(32, header_len - 1, 32):
        if dbf[offset] == 0x0D:
            break
        fields.append(dbf[offset:offset + 11].split(b"\x00")[0].decode("cp932", "replace"))

    assert "S_TKY2JGD" in fields


def test_全体で57847点():
    assert sum(r["n_points"] for r in EXPECTED) == TOTAL_POINTS


def test_すべて同じ収集回から取られている():
    """収集回が混ざったデータセットは出典として説明しづらい。"""
    assert {r["timestamp"] for r in EXPECTED} == {"20090217012940"}
    assert {r["warp_collection_id"] for r in EXPECTED} == {"20090319"}


def test_来歴に再取得できるだけの情報がある():
    for record in EXPECTED:
        assert record["original_url"].startswith("http://tochi.mlit.go.jp/")
        assert record["warp_raw_url"].endswith(record["original_url"])
        assert "id_/" in record["warp_raw_url"]
