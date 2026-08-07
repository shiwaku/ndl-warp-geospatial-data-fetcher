"""文字コード判定のテスト。

判定を誤ると文字化けした住所が静かに下流へ流れる。
**判定できたかどうかより、理由が付いているかが大事。**
"""

from __future__ import annotations

import pytest

from warpgeo import encoding

JAPANESE = "東京都千代田区永田町一丁目　地下水観測井"


@pytest.mark.parametrize("codec", ["cp932", "euc_jp", "utf-8"])
def test_日本語の文字コードを当てる(codec):
    detected, reason = encoding.detect(JAPANESE.encode(codec))
    assert detected == codec
    assert reason


def test_asciiは推定しない():
    assert encoding.detect(b"tokyo 2003") == ("ascii", "内容がすべてASCII")


def test_空なら空と言う():
    assert encoding.detect(b"")[0] == "ascii"


def test_どの候補でも読めなければ理由を添えてcp932にする():
    """判定不能を黙って握り潰さない。理由が「推定にすぎない」ことを示す。"""
    codec, reason = encoding.detect(b"\x81\x20\x8f\xff")   # どの候補でも不正な並び
    assert codec == "cp932"
    assert "読めない" in reason


def test_判定には必ず理由が付く():
    for sample in (JAPANESE.encode("cp932"), b"abc", b"\xff\xff"):
        assert encoding.detect(sample)[1]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("SJIS", "cp932"), ("shift_jis", "cp932"), ("UTF-8", "utf-8"),
     ("EUC-JP", "euc_jp"), ("932", "cp932"), (" ms932 ", "cp932"), ("なにこれ", None)],
)
def test_cpgの中身をcodec名に直す(text, expected):
    assert encoding.codec_from_cpg(text) == expected


def test_かな漢字が多いほど高く化けは低い():
    assert encoding.japanese_score("東京都") > encoding.japanese_score("abc")
    assert encoding.japanese_score("ЀЁЂ") < 0


def test_指定があれば推定しない():
    text, codec, reason = encoding.decode(JAPANESE.encode("cp932"), "cp932")
    assert text == JAPANESE
    assert (codec, reason) == ("cp932", "呼び出し側の指定")


def test_復号は例外にせず置換する():
    """途中で切れたテキストでも素性判定は続けたい。"""
    text, codec, _ = encoding.decode(JAPANESE.encode("cp932")[:-1])
    assert codec == "cp932"
    assert text.startswith("東京都")
