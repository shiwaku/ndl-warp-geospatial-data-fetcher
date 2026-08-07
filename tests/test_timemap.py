"""TimeMap（application/link-format）の解釈。"""

from __future__ import annotations

import pytest
from conftest import read_fixture

from warpgeo.timemap import parse_link_format


@pytest.fixture
def kantou():
    return parse_link_format(read_fixture("timemap_kantou.link"))


def test_収集回をすべて拾う(kantou):
    assert len(kantou) == 14
    assert kantou.original_url == "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data/kantou.zip"


def test_値の中のカンマで壊れない(kantou):
    """`datetime="Tue, 17 Feb 2009 01:29:40 GMT"` を素朴に split(",") すると壊れる。"""
    assert kantou.first().timestamp == "20041111072814"
    assert kantou.first().datetime.year == 2004


def test_時系列に並ぶ(kantou):
    times = [m.datetime for m in kantou]
    assert times == sorted(times)


def test_first_last_の二重掲載を潰す(kantou):
    """`rel="first memento"` は memento としても数えるが、重複させない。"""
    assert len({m.timestamp for m in kantou}) == len(kantou)
    assert "first" in kantou.first().rels
    assert "last" in kantou.latest().rels


def test_latest_は最後の収集(kantou):
    assert kantou.latest().timestamp == "20110302012512"


def test_nearest_は指定日時に一番近い収集を返す(kantou):
    assert kantou.nearest("2009").timestamp == "20090217012940"
    # 2010-10-01 の前後は 09-04（27日前）と 10-14（13日後）。後ろのほうが近い。
    assert kantou.nearest("20101001000000").timestamp == "20101014092925"
    assert kantou.nearest("1990").timestamp == "20041111072814"


def test_収集回が1件だけの場合():
    single = parse_link_format(read_fixture("timemap_single.link"))
    assert len(single) == 1
    assert single.first() == single.latest()


def test_memento_以外の行は数えない():
    text = (
        '<http://x.jp/a.zip>; rel="original",\n'
        '<https://warp.ndl.go.jp/collections/timemap/http://x.jp/a.zip>; rel="self",\n'
        '<https://warp.ndl.go.jp/collections/http://x.jp/a.zip>; rel="timegate",\n'
        '<https://warp.ndl.go.jp/web/20090217012940/http://x.jp/a.zip>; rel="memento"; '
        'datetime="Tue, 17 Feb 2009 01:29:40 GMT"\n'
    )
    timemap = parse_link_format(text)
    assert len(timemap) == 1
    assert timemap.original_url == "http://x.jp/a.zip"


def test_空の入力():
    assert not parse_link_format("")
