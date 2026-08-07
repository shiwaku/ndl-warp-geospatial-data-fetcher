"""WARP の URL 形式の組み立てと解釈。"""

from __future__ import annotations

import pytest

from warpgeo.urls import pad_timestamp, parse_target, raw_url, wrapper_url

ORIGINAL = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip"


@pytest.mark.parametrize(
    "url,expected_ts,expected_collection",
    [
        (ORIGINAL, None, None),
        (f"https://warp.ndl.go.jp/web/20090217012940/{ORIGINAL}", "20090217012940", None),
        (f"https://warp.ndl.go.jp/20090319/20090217012940id_/{ORIGINAL}",
         "20090217012940", "20090319"),
        (f"https://warp.ndl.go.jp/20090319/20090217012940/{ORIGINAL}",
         "20090217012940", "20090319"),
        (f"https://warp.ndl.go.jp/en/web/20090217012940/{ORIGINAL}", "20090217012940", None),
        (f"https://warp.ndl.go.jp/collections/{ORIGINAL}", None, None),
        (f"https://warp.ndl.go.jp/collections/timemap/{ORIGINAL}", None, None),
    ],
)
def test_原URLを取り出せる(url, expected_ts, expected_collection):
    target = parse_target(url)
    assert target.original_url == ORIGINAL
    assert target.timestamp == expected_ts
    assert target.collection_id == expected_collection


def test_桁の少ない収集日時は補完される():
    assert pad_timestamp("2009") == "20090101000000"
    assert pad_timestamp("200902") == "20090201000000"
    assert pad_timestamp("20090217") == "20090217000000"
    assert pad_timestamp("20090217012940") == "20090217012940"


def test_WARP以外のURLはそのまま原URL扱い():
    assert parse_target("https://example.jp/a.zip").original_url == "https://example.jp/a.zip"


def test_生データURLは旧式のコレクションID付き形式():
    """`/web/{ts}id_/` は 500 を返す。生データはこの形式でしか取れない。"""
    assert raw_url("20090319", "20090217012940", ORIGINAL) == (
        f"https://warp.ndl.go.jp/20090319/20090217012940id_/{ORIGINAL}"
    )
    assert wrapper_url("20090217012940", ORIGINAL) == (
        f"https://warp.ndl.go.jp/web/20090217012940/{ORIGINAL}"
    )


def test_WARPのURLだが形式が不明なら例外():
    with pytest.raises(ValueError):
        parse_target("https://warp.ndl.go.jp/info/WARP_help.html")
