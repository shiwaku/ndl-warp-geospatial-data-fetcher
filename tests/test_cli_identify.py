"""`warpgeo identify` のコマンドライン。

**このコマンドは WARP に一切アクセスしない。** 取得済みのバイト列を開くだけなので、
クライアントも案内も作らない。ここが崩れると、素性を見るたびにアーカイブ機関へ
リクエストが飛ぶ道具になってしまう。
"""

from __future__ import annotations

import json

from conftest import DATA

from warpgeo.cli import OFFLINE_COMMANDS, main
from warpgeo.store import RawStore

KANTOU = DATA / "kantou.zip"


def test_ファイルを指定して素性を出す(capsys):
    assert main(["identify", str(KANTOU)]) == 0
    out = capsys.readouterr().out

    assert "関東" in out
    assert "Shapefile" in out
    assert "11,361 件" in out
    assert "JGD2000" in out
    assert "二重変換の禁止" in out          # 見落とすと数百メートルずれる


def test_jsonで出せる(capsys):
    assert main(["identify", str(KANTOU), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)

    dataset = payload[0]["datasets"][0]
    assert dataset["name"] == "関東"
    assert dataset["crs"]["epsg"] == 4612
    assert dataset["quality"]["fallback"] > 0


def test_ファイル指定では勝手に書き出さない(tmp_path, capsys):
    assert main(["--work", str(tmp_path), "identify", str(KANTOU)]) == 0
    assert not (tmp_path / "identify.jsonl").exists()


def test_取得物を対象にすると来歴付きで書き出す(tmp_path, capsys):
    """アーカイブ由来のデータは出典が命。判定結果にも来歴がそのまま乗る。"""
    store = RawStore(tmp_path)
    store.put(
        KANTOU.read_bytes(),
        original_url="http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip",
        timestamp="20090217012940",
        memento_datetime="2009-02-17T01:29:40+00:00",
        collection_id="20090319",
        warp_raw_url="https://warp.ndl.go.jp/20090319/20090217012940id_/"
                     "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip",
        sniffed_format="zip",
    )

    assert main(["--work", str(tmp_path), "identify"]) == 0

    lines = (tmp_path / "identify.jsonl").read_text(encoding="utf-8").splitlines()
    payload = json.loads(lines[0])
    provenance = payload["provenance"]

    assert len(lines) == 1
    assert payload["datasets"][0]["n_features"] == 11361
    assert provenance["warp_collection_id"] == "20090319"
    assert provenance["timestamp"] == "20090217012940"
    assert "id_/" in provenance["warp_raw_url"]


def test_書き出しを止められる(tmp_path):
    store = RawStore(tmp_path)
    store.put(KANTOU.read_bytes(), original_url="http://x.jp/kantou.zip",
              timestamp="20090217012940", memento_datetime="2009-02-17T01:29:40+00:00",
              collection_id="20090319", warp_raw_url="https://warp.ndl.go.jp/x")

    assert main(["--work", str(tmp_path), "identify", "--no-save"]) == 0
    assert not (tmp_path / "identify.jsonl").exists()


def test_対象が無ければ使い方を示して終わる(tmp_path, capsys):
    assert main(["--work", str(tmp_path), "identify"]) == 2
    assert "先に fetch" in capsys.readouterr().err


def test_展開できなければ終了コードが1(tmp_path, capsys):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"PK\x03\x04" + b"\x00" * 40)

    assert main(["identify", str(broken)]) == 1
    assert "展開できない" in capsys.readouterr().err


def test_識別はオフラインのコマンドに入っている():
    """ここに入っていないと WARP クライアントが作られ、案内まで出る。"""
    assert "identify" in OFFLINE_COMMANDS


def test_行数の上限を指定できる(capsys):
    assert main(["identify", str(KANTOU), "--max-rows", "100", "--json"]) == 0
    quality = json.loads(capsys.readouterr().out)[0]["datasets"][0]["quality"]

    assert quality["sampled"] is True
    assert quality["n"] == 100
