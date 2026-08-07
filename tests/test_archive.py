"""展開層のテスト。

合成した書庫で境界（入れ子・上限・壊れた書庫）を確かめ、
最後に実データで cp932 ファイル名の復元を確かめる。
"""

from __future__ import annotations

import gzip
import io
import tarfile
import zipfile

import pytest
from conftest import DATA, make_zip

from warpgeo.archive import (
    NEST,
    Limits,
    container_of,
    restore_name,
    safe_path,
    unpack,
)

SHP_HEADER = b"\x00\x00\x27\x0a" + b"\x00" * 96


# -- ファイル名の復元 ----------------------------------------------------------


def test_cp437として読まれた名前をcp932に戻せる():
    assert restore_name("è╓ôî.shp") == ("関東.shp", True)


def test_ascii名は触らない():
    assert restore_name("kantou.shp") == ("kantou.shp", False)


def test_utf8フラグが立っていれば触らない():
    """フラグが立っているならzipfileの解釈が正しい。壊すほうが害。"""
    assert restore_name("関東.shp", utf8_flag=True) == ("関東.shp", False)


def test_復元できない名前はそのまま返す():
    name = "日本語だがcp437に戻せない"
    assert restore_name(name) == (name, False)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "etc/passwd"),
        ("/abs/path.shp", "abs/path.shp"),
        ("dir\\sub\\name.shp", "dir/sub/name.shp"),
        ("", "unnamed"),
        ("..", "unnamed"),
    ],
)
def test_書き出しても外に出ないパスに正規化する(raw, expected):
    assert safe_path(raw) == expected


# -- 展開 ----------------------------------------------------------------------


def test_容れ物でなければそれ自身を1件返す():
    result = unpack(SHP_HEADER, "kantou.shp")
    assert len(result) == 1
    member = result.members[0]
    assert member.path == "kantou.shp"
    assert member.container == ""
    assert member.depth == 0
    assert member.suffix == ".shp"


def test_zipを展開して入れ子のパスを付ける():
    data = make_zip({"a.shp": SHP_HEADER, "sub/b.dbf": b"\x03zzz"})
    result = unpack(data, "x.zip")
    assert [m.path for m in result] == [f"x.zip{NEST}a.shp", f"x.zip{NEST}sub/b.dbf"]
    assert {m.container for m in result} == {"zip"}


def test_合成した壊れたzipが実物と同じ書き方になっている():
    """`conftest` の細工（`Cp932ZipInfo`）が効かなくなったらここで気づく。

    `zipfile` の内部メソッドを差し替えて作っているので、Python 側の変更で
    黙って「UTF-8フラグ付きの正しい zip」になりうる。そうなると復元のテストが
    **何も検証していない**のに通ってしまう。
    """
    data = make_zip({"関東.shp": SHP_HEADER}, cp932_names=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info, = zf.infolist()

    assert not info.flag_bits & 0x800          # UTF-8 フラグが立っていない
    assert info.filename != "関東.shp"          # cp437 として読まれている


def test_zip内のcp932名を復元する():
    data = make_zip({"関東.shp": SHP_HEADER}, cp932_names=True)
    member = unpack(data, "kantou.zip").members[0]
    assert member.name == "関東.shp"
    assert member.raw_path != member.path        # 復元前も残す


def test_入れ子のzipを再帰的に開く():
    inner = make_zip({"関東.shp": SHP_HEADER}, cp932_names=True)
    outer = make_zip({"inner.zip": inner})
    result = unpack(outer, "outer.zip")
    assert [m.path for m in result] == [f"outer.zip{NEST}inner.zip{NEST}関東.shp"]
    assert result.members[0].depth == 2


def test_深すぎる入れ子は失敗として残す():
    """黙って落とすと「無かった」のか「開けなかった」のか後から判らない。"""
    data = make_zip({"inner.zip": make_zip({"a.shp": SHP_HEADER})})
    result = unpack(data, "x.zip", limits=Limits(max_depth=1))
    assert len(result) == 0
    assert len(result.failures) == 1
    assert "深すぎる" in result.failures[0].reason


def test_件数の上限に当たったら打ち切りを申告する():
    data = make_zip({f"f{i}.shp": SHP_HEADER for i in range(10)})
    result = unpack(data, "x.zip", limits=Limits(max_members=3))
    assert len(result) == 3
    assert result.truncated


def test_総バイト数の上限に当たったら打ち切りを申告する():
    data = make_zip({f"f{i}.shp": SHP_HEADER for i in range(5)})
    result = unpack(data, "x.zip", limits=Limits(max_bytes=len(SHP_HEADER) * 2))
    assert len(result) == 2
    assert result.truncated


def test_壊れたzipは失敗として残す():
    broken = b"PK\x03\x04" + b"\x00" * 40
    result = unpack(broken, "broken.zip")
    assert len(result) == 0
    assert result.failures and "開けない" in result.failures[0].reason


def test_中身が空のzipは失敗として残す():
    result = unpack(make_zip({}), "empty.zip")
    assert result.failures and "空" in result.failures[0].reason


def test_gzipを展開して拡張子を落とす():
    data = gzip.compress(SHP_HEADER)
    member = unpack(data, "kantou.shp.gz").members[0]
    assert member.path == f"kantou.shp.gz{NEST}kantou.shp"


def test_tarを展開する():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo("a.shp")
        info.size = len(SHP_HEADER)
        tf.addfile(info, io.BytesIO(SHP_HEADER))
    member = unpack(buf.getvalue(), "x.tar").members[0]
    assert member.path == f"x.tar{NEST}a.shp"


def test_自己解凍exeからzipを切り出す():
    """MZ で始まる実行ファイルの後ろに zip が続く、当時よくあった形。"""
    payload = make_zip({"関東.shp": SHP_HEADER}, cp932_names=True)
    sfx = b"MZ" + b"\x90" * 2048 + payload
    result = unpack(sfx, "setup.exe")
    assert [m.name for m in result] == ["関東.shp"]
    assert "自己解凍 exe から切り出した" in result.members[0].caveats


def test_書庫の入っていない自己解凍exeは失敗として残す():
    result = unpack(b"MZ" + b"\x90" * 1024, "setup.exe")
    assert result.failures and "見つからない" in result.failures[0].reason


def test_開けないlzhは理由を添えて失敗として残す():
    """当時の日本では lzh が主流。「非対応」で黙らせず、必ず理由を残す。

    展開手段（`lhafile` / `lha` / `7z`）が何もない環境と、あるが中身が壊れている環境で
    **理由の文面は違う**。文面ではなく「理由が付いていること」を確かめる。
    ここを文面で縛ると、7z が入っている CI だけ落ちる。
    """
    data = b"\x20\x00-lh5-" + b"\x00" * 64      # lzh を騙るだけの壊れたバイト列
    result = unpack(data, "data.lzh")

    assert len(result) == 0
    assert len(result.failures) == 1
    failure = result.failures[0]
    assert failure.path == "data.lzh"
    assert failure.reason.strip()               # 空の理由は理由ではない


# -- 容れ物の判定 --------------------------------------------------------------


def test_容れ物かどうかは拡張子ではなく中身で決める():
    """`.zip` という名前の lzh も、拡張子の無い zip も実在する。"""
    assert container_of(make_zip({"a.shp": SHP_HEADER}), "data.dat").key == "zip"
    assert container_of(SHP_HEADER, "kantou.zip") is None


# -- 実データ ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "stem"),
    [("kantou.zip", "関東"), ("hokkaido.zip", "北海道"), ("c_shikoku.zip", "中国・四国")],
)
def test_実データのzipから日本語名のシェープファイルが出てくる(filename, stem):
    result = unpack((DATA / filename).read_bytes(), filename)
    names = sorted(m.name for m in result)
    assert names == [f"{stem}.dbf", f"{stem}.shp", f"{stem}.shx"]
    assert not result.failures
    assert not result.truncated
