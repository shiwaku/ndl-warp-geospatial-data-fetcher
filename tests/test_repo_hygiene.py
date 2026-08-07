"""リポジトリ自体の健全性。公開したときに事故る種類のものを機械的に止める。

ここで見ているのは、**ローカルでは何の異常も出ないのに公開すると壊れている**類の問題。
実際に2件やらかしたので、その再発防止として置いてある。

  1. LICENSE に日本語の但し書きを足したら、GitHub のライセンス判定が
     MIT から Other (NOASSERTION) に落ちた
  2. .gitignore の `data/` にアンカーが無く、tests/data/ まで巻き添えで無視され、
     テストデータが1バイトもコミットされていなかった
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# MIT ライセンスの定型文（著作権行を除く）。GitHub の判定はこれとの一致を前提にしている。
MIT_BODY = """\
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""


def test_LICENSEは定型文のまま():
    """注釈を足すと GitHub がライセンスを判定できなくなる。但し書きは README に書くこと。"""
    text = (ROOT / "LICENSE").read_text(encoding="utf-8").strip()

    assert text.startswith("MIT License")
    assert text.endswith("SOFTWARE.")
    assert MIT_BODY in text

    body_only = text.replace("MIT License", "", 1)
    body_only = re.sub(r"Copyright \(c\) \d{4}.*", "", body_only, count=1)
    assert body_only.strip() == MIT_BODY, (
        "LICENSE に定型文以外が含まれている。GitHub の判定が Other に落ちる。"
        "プロジェクト固有の条件は README に書くこと"
    )


def _tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        pytest.skip("git 管理下ではない")
    return result.stdout.splitlines()


def test_テストデータがコミット対象に入っている():
    """`.gitignore` のアンカー漏れで tests/data/ が丸ごと無視されたことがある。"""
    tracked = _tracked_files()
    zips = [
        p for p in tracked
        if p.startswith("tests/data/groundwater2003/") and p.endswith(".zip")
    ]
    assert len(zips) == 8, f"テストデータが8本揃っていない: {len(zips)} 本"


def test_作業ディレクトリがコミットされていない():
    """work/ は取得物の置き場。ここが入ると WARP 由来のデータを無自覚に再配布してしまう。"""
    leaked = [p for p in _tracked_files() if p.startswith(("work/", "out/", "data/"))]
    assert not leaked, f"公開してはいけないパスが git 管理下にある: {leaked[:5]}"


def test_WARP由来のデータはtests_data配下だけ():
    """データを溜める場所ではない（DESIGN.md 7.2）。例外を増やすならここを直すこと。"""
    binary_suffixes = (".zip", ".lzh", ".shp", ".dbf", ".pdf", ".tif", ".kmz", ".exe")
    tracked = _tracked_files()
    stray = [
        p for p in tracked
        if p.lower().endswith(binary_suffixes) and not p.startswith("tests/data/")
    ]
    assert not stray, f"tests/data/ の外にデータらしきファイルがある: {stray}"
