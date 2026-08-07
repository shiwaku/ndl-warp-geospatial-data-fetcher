"""保管と来歴。"""

from __future__ import annotations

import json

from warpgeo.store import RawStore, filename_from_url

ARGS = dict(
    original_url="http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip",
    timestamp="20090217012940",
    memento_datetime="2009-02-17T01:29:40+00:00",
    collection_id="20090319",
    warp_raw_url="https://warp.ndl.go.jp/20090319/20090217012940id_/http://tochi.mlit.go.jp/a.zip",
)


def test_保存して読み戻せる(tmp_path):
    store = RawStore(tmp_path)
    record = store.put(b"PK\x03\x04data", **ARGS)

    assert store.read(record) == b"PK\x03\x04data"
    assert store.exists(record)
    assert store.get(ARGS["original_url"], ARGS["timestamp"]) == record


def test_来歴に必要な3点が揃う(tmp_path):
    """原URL・収集日時・コレクションID。これで第三者が再取得できる。"""
    record = RawStore(tmp_path).put(b"x", **ARGS)
    assert record.original_url and record.memento_datetime and record.warp_collection_id


def test_同じ中身は1つのファイルに集約される(tmp_path):
    store = RawStore(tmp_path)
    store.put(b"same bytes", **ARGS)
    store.put(b"same bytes", **{**ARGS, "timestamp": "20110302012512"})

    assert len(list(store.raw_dir.iterdir())) == 1
    assert len(store) == 2  # 収集回としては別レコード


def test_インデックスを読み直せる(tmp_path):
    store = RawStore(tmp_path)
    record = store.put(b"payload", **ARGS)

    reloaded = RawStore(tmp_path)
    assert len(reloaded) == 1
    assert reloaded.get(ARGS["original_url"], ARGS["timestamp"]) == record


def test_インデックスはJSONL(tmp_path):
    store = RawStore(tmp_path)
    store.put(b"payload", **ARGS)

    lines = store.index_path.read_text(encoding="utf-8").strip().splitlines()
    entry = json.loads(lines[0])
    assert entry["warp_collection_id"] == "20090319"
    assert entry["sha256"]


def test_壊れた行があっても読める(tmp_path):
    store = RawStore(tmp_path)
    store.put(b"payload", **ARGS)
    with store.index_path.open("a", encoding="utf-8") as fh:
        fh.write("これはJSONではない\n")

    assert len(RawStore(tmp_path)) == 1


def test_ファイル名の取り出し():
    assert filename_from_url("http://x.jp/a/b/kantou.zip") == "kantou.zip"
    assert filename_from_url("http://x.jp/a/%E9%96%A2%E6%9D%B1.zip") == "関東.zip"
    assert filename_from_url("http://x.jp/") == "index.html"
