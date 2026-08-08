"""`warpgeo fetch` の候補の絞り込み（--at / --include / --exclude）。

実データでは「一覧ページに47都道府県と地域別8本が混在していて、欲しいのは
座標を持つ後者だけ」「一覧ページを辿った収集回ではなく、実体が充実している
別の収集回から取りたい」という工程が必ず入る。ここが道具側に無いと、
利用者が manifest を自分で書き換えることになる。

**--dry-run で完結するので WARP には接続しない。**
"""

from __future__ import annotations

import json

from warpgeo.cli import main

LISTING_TS = "20041111072814"      # 一覧ページが収集された回
ENTITY_TS = "20090217012940"       # 実体が充実している回
BASE = "http://tochi.mlit.go.jp/tockok/tochimizu/F9/data"

REGIONS = ["kantou.zip", "hokkaido.zip", "kyuushuu.zip"]
PREFECTURES = ["01.zip", "13.zip", "47.zip"]


def _manifest(tmp_path, names, score=1):
    path = tmp_path / "manifest.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for name in names:
            entry = {"url": f"{BASE}/{name}", "timestamp": LISTING_TS,
                     "format_key": "zip", "score": score}
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


def test_atはmanifestの収集回を上書きする(tmp_path, capsys):
    # 上書きしないと、一覧ページを辿った収集回のまま実体を取ってしまう。
    # この道具で一番起きやすい間違いなので、黙って無視してはいけない。
    path = _manifest(tmp_path, REGIONS)

    assert main(["fetch", "--manifest", str(path), "--at", ENTITY_TS, "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert out.count(f"@{ENTITY_TS}") == len(REGIONS)
    assert LISTING_TS not in out


def test_atを省くとmanifestの収集回を使う(tmp_path, capsys):
    path = _manifest(tmp_path, REGIONS)

    assert main(["fetch", "--manifest", str(path), "--dry-run"]) == 0

    assert capsys.readouterr().out.count(f"@{LISTING_TS}") == len(REGIONS)


def test_excludeで都道府県別を落とせる(tmp_path, capsys):
    # 実例そのもの: 55候補のうち 01.zip〜47.zip を落として地域別8本だけ残す。
    path = _manifest(tmp_path, REGIONS + PREFECTURES)

    assert main(["fetch", "--manifest", str(path), "--exclude", "[0-9]*", "--dry-run"]) == 0

    captured = capsys.readouterr()
    for name in REGIONS:
        assert name in captured.out
    for name in PREFECTURES:
        assert name not in captured.out
    assert "除外: 3 件" in captured.err      # 落としたことを黙っていない


def test_includeで欲しいものだけ取れる(tmp_path, capsys):
    path = _manifest(tmp_path, REGIONS + PREFECTURES)

    assert main(["fetch", "--manifest", str(path), "--include", "kantou.zip", "--dry-run"]) == 0

    captured = capsys.readouterr()
    assert "kantou.zip" in captured.out
    assert "hokkaido.zip" not in captured.out
    assert "01.zip" not in captured.out


def test_絞り込みで空になったら理由を告げて失敗する(tmp_path, capsys):
    # 空振りを 0 で返すと「元々候補が無かった」と読み違える。
    path = _manifest(tmp_path, REGIONS)

    assert main(["fetch", "--manifest", str(path), "--include", "*.shp", "--dry-run"]) == 2

    err = capsys.readouterr().err
    assert "残らなかった" in err
    assert "--include/--exclude" in err


def test_スコアで落とした件数も告げる(tmp_path, capsys):
    # リンクテキストが地名だけでスコア1に留まるのは実データでは普通のこと。
    # --min-score 2 でまるごと空振りしたと分かるようにしておく。
    path = _manifest(tmp_path, REGIONS, score=1)

    assert main(["fetch", "--manifest", str(path), "--min-score", "2", "--dry-run"]) == 2

    err = capsys.readouterr().err
    assert "スコア 2 未満で除外: 3 件" in err
