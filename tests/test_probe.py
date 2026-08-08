"""収集回ごとの大きさを実測して比べる（`timemap --sizes`）。

TimeMap は日時しか返さないので、「どの回が充実しているか」は日時からは判らない。
配布開始直後でまだ中身が無い回、閉鎖直前でファイルが消えている回、実体が揃った回
——この3つを見分けられることを確かめる。

**WARP には接続しない。** `httpx.MockTransport` で応答を組み立てている。
"""

from __future__ import annotations

import json
import re

import httpx
import pytest
from conftest import ORIGINAL_ZIP, make_client, read_fixture

from warpgeo.cli import main
from warpgeo.probe import probe_captures, recommend, sample
from warpgeo.timemap import get_timemap, parse_link_format

COLLECTION_ID = "20090319"

# fixture の 14回に対応する応答。実データの典型的な形を写している。
#   最古 = 配布が始まったばかりで中身が小さい
#   中盤 = 実体が揃っている（サイズは横並びになる）
#   最新 = サイト閉鎖の直前でファイルが消え、エラーページが保存されている
SMALL_AT = "20041111072814"     # 最古
HTML_AT = "20110302012512"      # 最新
SMALL_SIZE = 12_043
FULL_SIZE = 859_109
HTML_SIZE = 4_210

WRAPPER = read_fixture("wrapper_kantou.html")


def _wrapper_for(timestamp: str) -> str:
    """要求された収集回を映した閲覧用HTMLを作る。

    実物と同じく iframe に `/{コレクションID}/{ts}/` が入る。
    ここが収集回ごとに変わらないと、解決のたびに同じ回を指してしまう。
    """
    return re.sub(r"/\d{8}/\d{14}/", f"/{COLLECTION_ID}/{timestamp}/", WRAPPER)


def _handler(log: list[str] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if log is not None:
            log.append(f"{request.method} {url}")
        path = url.split("warp.ndl.go.jp", 1)[1]

        if path.startswith("/collections/timemap/"):
            return httpx.Response(200, text=read_fixture("timemap_kantou.link"),
                                  headers={"Content-Type": "application/link-format"})

        m = re.search(r"/(\d{14})(?:id_)?/", path)
        timestamp = m.group(1) if m else ""

        if path.startswith("/web/"):
            return httpx.Response(200, text=_wrapper_for(timestamp),
                                  headers={"Content-Type": "text/html"})

        if "id_/" in path:
            if timestamp == HTML_AT:
                # ファイルが消えた後の収集。WARP はエラーページを保存している。
                return httpx.Response(200, headers={"Content-Type": "text/html;charset=UTF-8",
                                                    "Content-Length": str(HTML_SIZE)})
            size = SMALL_SIZE if timestamp == SMALL_AT else FULL_SIZE
            return httpx.Response(200, headers={"Content-Type": "application/zip",
                                                "Content-Length": str(size)})
        return httpx.Response(404, text="unexpected")

    return handler


@pytest.fixture
def timemap():
    return parse_link_format(read_fixture("timemap_kantou.link"), ORIGINAL_ZIP)


# -- 標本の取り方 --------------------------------------------------------------


def test_標本には最古と最新を必ず含める(timemap):
    # 両端は外れ値になりやすい。避けるべき回を見つけるためにこそ測る値打ちがある。
    picked = sample(timemap.mementos, 5)

    assert len(picked) == 5
    assert picked[0] == timemap.first()
    assert picked[-1] == timemap.latest()


def test_収集回より多い標本を求めても全部返るだけ(timemap):
    assert len(sample(timemap.mementos, 999)) == len(timemap)
    assert len(sample(timemap.mementos, None)) == len(timemap)


def test_標本は時系列に散る(timemap):
    picked = sample(timemap.mementos, 4)
    stamps = [m.timestamp for m in picked]

    assert stamps == sorted(stamps)
    assert len(set(stamps)) == 4


# -- 実測 ----------------------------------------------------------------------


def test_収集回ごとの大きさを測れる(timemap):
    client = make_client(_handler())

    probes = probe_captures(client, timemap, limit=5)

    measured = {p.timestamp: p.size for p in probes}
    assert measured[SMALL_AT] == SMALL_SIZE
    assert measured[HTML_AT] == HTML_SIZE


def test_1回につき2リクエストしか使わない(timemap):
    # 閲覧用HTML（コレクションID解決）と HEAD の2本。本文は落とさない。
    log: list[str] = []
    client = make_client(_handler(log))

    probe_captures(client, timemap, limit=3)

    assert len(log) == 6
    assert sum(1 for line in log if line.startswith("HEAD ")) == 3


def test_データではなくHTMLが返る回は使えないと判定する(timemap):
    client = make_client(_handler())

    probes = probe_captures(client, timemap, limit=5)

    closed = next(p for p in probes if p.timestamp == HTML_AT)
    assert closed.is_html
    assert not closed.usable


def test_一回失敗しても残りを測り続ける(timemap):
    def handler(request: httpx.Request) -> httpx.Response:
        if SMALL_AT in str(request.url) and "/web/" in str(request.url):
            return httpx.Response(404, text="no wrapper")
        return _handler()(request)

    probes = probe_captures(make_client(handler), timemap, limit=5)

    failed = next(p for p in probes if p.timestamp == SMALL_AT)
    assert failed.error and not failed.usable
    assert sum(1 for p in probes if p.usable) >= 3     # 残りは測れている


# -- 推奨 ----------------------------------------------------------------------


def test_最大サイズの回を薦める(timemap):
    probes = probe_captures(make_client(_handler()), timemap, limit=5)

    best = recommend(probes)

    assert best is not None
    assert best.size == FULL_SIZE
    assert best.timestamp != SMALL_AT     # 中身が小さい最古は薦めない
    assert best.timestamp != HTML_AT      # HTML が返る最新も薦めない


def test_同点なら最も古い回を薦める(timemap):
    # 中身が同じなら、配布当時の姿に近いほうを採る。
    probes = probe_captures(make_client(_handler()), timemap, limit=None)
    best = recommend(probes)

    tied = [p for p in probes if p.usable and p.size == best.size]
    assert best.timestamp == min(p.timestamp for p in tied)


def test_使える回が無ければ薦めない():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/collections/timemap/" in url:
            return httpx.Response(200, text=read_fixture("timemap_single.link"),
                                  headers={"Content-Type": "application/link-format"})
        if "/web/" in url:
            return httpx.Response(200, text=_wrapper_for("20090217012940"),
                                  headers={"Content-Type": "text/html"})
        return httpx.Response(200, headers={"Content-Type": "text/html", "Content-Length": "512"})

    client = make_client(handler)
    probes = probe_captures(client, get_timemap(client, ORIGINAL_ZIP), limit=None)

    assert recommend(probes) is None


# -- CLI -----------------------------------------------------------------------


def test_sizesで比較表と推奨を出す(monkeypatch, capsys):
    monkeypatch.setattr("warpgeo.cli.build_client", lambda args: make_client(_handler()))

    assert main(["timemap", ORIGINAL_ZIP, "--sizes"]) == 0

    captured = capsys.readouterr()
    assert "859,109 bytes" in captured.out
    assert "★ 推奨" in captured.out
    assert "データではなくHTMLが返る" in captured.out
    assert "推奨 --at " in captured.err
    assert "identify で確かめる" in captured.err       # サイズは代用の指標にすぎない


def test_sizesは何リクエスト使うかを先に告げる(monkeypatch, capsys):
    monkeypatch.setattr("warpgeo.cli.build_client", lambda args: make_client(_handler()))

    assert main(["timemap", ORIGINAL_ZIP, "--sizes", "--limit", "3"]) == 0

    assert "3 回を実測する" in capsys.readouterr().err


def test_sizesをjsonで出せる(monkeypatch, capsys):
    monkeypatch.setattr("warpgeo.cli.build_client", lambda args: make_client(_handler()))

    assert main(["timemap", ORIGINAL_ZIP, "--sizes", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 14
    assert payload["recommended"] not in (SMALL_AT, HTML_AT)
    assert any(p["usable"] is False for p in payload["probed"])


def test_sizes無しでは実測しないが選択肢は案内する(monkeypatch, capsys):
    log: list[str] = []
    monkeypatch.setattr("warpgeo.cli.build_client", lambda args: make_client(_handler(log)))

    assert main(["timemap", ORIGINAL_ZIP]) == 0

    captured = capsys.readouterr()
    assert not any(line.startswith("HEAD ") for line in log)
    assert "--sizes" in captured.err


def test_全部同じ大きさなら最大サイズとは言わない(monkeypatch, capsys):
    # 一度置かれたきり更新されていないファイルでは、これが普通に起きる。
    # 「最大サイズの回」と言うのは正確でないので、そう言わないことを確かめる。
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/collections/timemap/" in url:
            return httpx.Response(200, text=read_fixture("timemap_kantou.link"),
                                  headers={"Content-Type": "application/link-format"})
        ts = re.search(r"/(\d{14})(?:id_)?/", url).group(1)
        if "/web/" in url:
            return httpx.Response(200, text=_wrapper_for(ts),
                                  headers={"Content-Type": "text/html"})
        return httpx.Response(200, headers={"Content-Type": "application/zip",
                                            "Content-Length": str(FULL_SIZE)})

    monkeypatch.setattr("warpgeo.cli.build_client", lambda args: make_client(handler))

    assert main(["timemap", ORIGINAL_ZIP, "--sizes", "--limit", "3"]) == 0

    err = capsys.readouterr().err
    assert "すべて同じ大きさ" in err
    assert "最大サイズの回（" not in err
