#!/usr/bin/env python3
"""このディレクトリのテストデータを WARP から取り直す。

`warpgeo` を実際に使って、地下水データベース2003年版の地域別シェープファイル8本を
取得する。**この道具が本当に動くことを示す最小の実例**でもある。

    python tests/data/groundwater2003/fetch.py            # 取得して上書き
    python tests/data/groundwater2003/fetch.py --verify   # 取得せず sha256 だけ突合

WARP に対して 8回×2 弱のリクエストを投げる（コレクションIDのキャッシュが効くので
実際は9回程度）。既定の 1リクエスト2秒 間隔で、30秒ほどかかる。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / "expected.jsonl"

# インストールせずにソースツリーから直接実行しても動くようにしておく
sys.path.insert(0, str(HERE.parents[2]))

from warpgeo import CaptureResolver, WarpClient, fetch_raw  # noqa: E402


def load_expected() -> list[dict]:
    with EXPECTED.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def verify_local(records: list[dict]) -> int:
    """手元のファイルが expected.jsonl と一致するか見る。WARP は叩かない。"""
    bad = 0
    for record in records:
        path = HERE / record["filename"]
        if not path.exists():
            print(f"  欠落  {record['filename']}")
            bad += 1
            continue
        data = path.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != record["sha256"]:
            print(f"  不一致 {record['filename']}\n"
                  f"        expected {record['sha256']}\n        actual   {actual}")
            bad += 1
        else:
            print(f"  一致  {record['filename']}  {len(data):,} bytes  "
                  f"{record['n_points']:,} 点")
    return bad


def refetch(records: list[dict]) -> int:
    """WARP から取り直して保存する。"""
    bad = 0
    with WarpClient() as client:
        resolver = CaptureResolver(client)
        for record in records:
            result = fetch_raw(
                client, record["original_url"], record["timestamp"], resolver=resolver
            )
            actual = hashlib.sha256(result.data).hexdigest()
            mark = "一致" if actual == record["sha256"] else "不一致"
            if actual != record["sha256"]:
                bad += 1
            (HERE / record["filename"]).write_bytes(result.data)
            print(f"  {mark}  {record['filename']}  {len(result.data):,} bytes  "
                  f"@{result.capture.timestamp}")
        print(f"\nコレクションID解決の節約: {resolver.requests_saved} リクエスト")
    return bad


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true",
                        help="WARP を叩かず、手元のファイルだけ検証する")
    args = parser.parse_args()

    records = load_expected()
    bad = verify_local(records) if args.verify else refetch(records)

    total_points = sum(r["n_points"] for r in records)
    total_bytes = sum(r["size"] for r in records)
    print(f"\n{len(records)} ファイル / {total_bytes:,} バイト / {total_points:,} 点")
    if bad:
        print(f"{bad} 件が期待値と違う", file=sys.stderr)
        return 1
    print("すべて期待値どおり")
    return 0


if __name__ == "__main__":
    sys.exit(main())
