"""WARP の URL 組み立てと解釈。

WARP には3種類の URL 形式があり、返るものが違う。混同すると事故る。

    /collections/timemap/{原URL}        TimeMap（収集日時の一覧）
    /web/{ts}/{原URL}                   閲覧用HTML（**生データではない**）
    /{コレクションID}/{ts}id_/{原URL}     生データ

`/web/{ts}id_/` は 500 を返す。生データは旧式の
`/{コレクションID}/{ts}id_/` でしか取れず、コレクションIDは TimeMap には
含まれていない（閲覧用HTMLから抜くしかない。resolve.py 参照）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

WARP_HOSTS = ("warp.ndl.go.jp", "warp.da.ndl.go.jp")
WARP_BASE = "https://warp.ndl.go.jp"

# /web/20090217012940/http://... や /20090319/20090217012940id_/http://...
_WARP_PATH = re.compile(
    r"^/(?:(?:en|ja)/)?"                 # 言語プレフィックス（任意）
    r"(?:web|(?P<collection>\d{8}))/"
    r"(?P<timestamp>\d{4,14})"
    r"(?P<modifier>[a-z]{2}_)?/"
    r"(?P<original>.+)$",
    re.S,
)
_COLLECTIONS_PATH = re.compile(r"^/(?:(?:en|ja)/)?collections/(?:timemap/)?(?P<original>.+)$", re.S)


@dataclass(frozen=True)
class WarpTarget:
    """利用者が指定した対象を、原URL と（あれば）収集日時に分解したもの。"""

    original_url: str
    timestamp: str | None = None
    collection_id: str | None = None


def parse_target(url: str) -> WarpTarget:
    """原URL でも WARP URL でも受け取って `WarpTarget` にする。

    >>> parse_target("https://warp.ndl.go.jp/web/20090217012940/http://x.jp/a.zip")
    WarpTarget(original_url='http://x.jp/a.zip', timestamp='20090217012940', collection_id=None)
    >>> parse_target("http://x.jp/a.zip")
    WarpTarget(original_url='http://x.jp/a.zip', timestamp=None, collection_id=None)
    """
    url = url.strip()
    split = urlsplit(url)
    if split.hostname not in WARP_HOSTS:
        return WarpTarget(original_url=url)

    # urlsplit は path 中の生の "http://" を保つが、クエリを切り出してしまうので
    # スキーム＋ホストを除いた残り全部を自前で取り直す。
    remainder = url.split(split.netloc, 1)[1]

    if m := _WARP_PATH.match(remainder):
        return WarpTarget(
            original_url=_restore_scheme(m.group("original")),
            timestamp=pad_timestamp(m.group("timestamp")),
            collection_id=m.group("collection"),
        )
    if m := _COLLECTIONS_PATH.match(remainder):
        return WarpTarget(original_url=_restore_scheme(m.group("original")))
    raise ValueError(f"WARP の URL として解釈できない: {url}")


def _restore_scheme(original: str) -> str:
    """`http:/example.jp` のように潰れたスキームを戻す。"""
    original = re.sub(r"^(https?):/{1,2}", r"\1://", original)
    if not original.startswith(("http://", "https://")):
        original = "http://" + original.lstrip("/")
    return original


def pad_timestamp(ts: str) -> str:
    """`2009` → `20090101000000` のように14桁に伸ばす。"""
    ts = re.sub(r"\D", "", ts)
    if not ts:
        raise ValueError("空のタイムスタンプ")
    if len(ts) > 14:
        raise ValueError(f"14桁を超えるタイムスタンプ: {ts}")
    return ts + "0101000000"[len(ts) - 4 :] if len(ts) >= 4 else ts.ljust(14, "0")


def timemap_url(original_url: str, base: str = WARP_BASE) -> str:
    return f"{base}/collections/timemap/{original_url}"


def timegate_url(original_url: str, base: str = WARP_BASE) -> str:
    return f"{base}/collections/{original_url}"


def wrapper_url(timestamp: str, original_url: str, base: str = WARP_BASE) -> str:
    """閲覧用HTML。コレクションIDを取り出すためだけに使う。"""
    return f"{base}/web/{timestamp}/{original_url}"


def raw_url(collection_id: str, timestamp: str, original_url: str, base: str = WARP_BASE) -> str:
    """生データ。**この形式だけが実バイトを返す。**"""
    return f"{base}/{collection_id}/{timestamp}id_/{original_url}"
