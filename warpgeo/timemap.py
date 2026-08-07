"""Memento TimeMap（RFC 7089）の取得と解釈。

WARP には Wayback の CDX API に相当するものが無く、URL の前方一致列挙はできない。
既知URLに対する収集日時の一覧を得る唯一の手段がこの TimeMap。

    GET /collections/timemap/{原URL}  →  200 application/link-format

収集回はURLごとに違う。同じディレクトリでも一覧ページは1回しか収集されていないのに
実体ファイルは4回収集されている、ということが普通に起きる。
「どの収集回のHTMLから辿るか」と「どの収集回の実体を取るか」は別に扱うこと。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from .client import WarpClient
from .errors import NotArchivedError, WarpHTTPError
from .urls import pad_timestamp, timemap_url

_TS_IN_URL = re.compile(r"/(?:web|\d{8})/(\d{14})(?:[a-z]{2}_)?/")
_ENTRY = re.compile(r"^<(?P<uri>[^>]*)>\s*(?P<params>.*)$", re.S)
_PARAM = re.compile(r';\s*(?P<key>[A-Za-z][\w-]*)\s*=\s*(?:"(?P<qval>[^"]*)"|(?P<val>[^;,]*))')


@dataclass(frozen=True)
class Memento:
    """1件の収集（キャプチャ）。"""

    url: str
    timestamp: str
    datetime: datetime
    rels: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.timestamp}  {self.datetime:%Y-%m-%d %H:%M:%S} UTC  {self.url}"


@dataclass(frozen=True)
class TimeMap:
    original_url: str
    mementos: tuple[Memento, ...]

    def __len__(self) -> int:
        return len(self.mementos)

    def __iter__(self) -> Iterator[Memento]:
        return iter(self.mementos)

    def __bool__(self) -> bool:
        return bool(self.mementos)

    def first(self) -> Memento:
        return self.mementos[0]

    def latest(self) -> Memento:
        return self.mementos[-1]

    def nearest(self, timestamp: str) -> Memento:
        """指定日時に最も近い収集を返す。WARP 側の丸めに頼らず自前で選ぶ。"""
        target = _parse_timestamp(pad_timestamp(timestamp))
        return min(self.mementos, key=lambda m: abs((m.datetime - target).total_seconds()))


def _parse_timestamp(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=UTC)


def _split_entries(text: str) -> list[str]:
    """link-format をエントリに分割する。

    `datetime="Tue, 17 Feb 2009 01:29:40 GMT"` のように**値の中にカンマが入る**ため、
    素朴な `split(",")` は壊れる。山括弧と引用符の内側を数えながら切る。
    """
    entries: list[str] = []
    buf: list[str] = []
    in_angle = in_quote = False
    for ch in text:
        if in_quote:
            buf.append(ch)
            if ch == '"':
                in_quote = False
            continue
        if ch == '"':
            in_quote = True
        elif ch == "<":
            in_angle = True
        elif ch == ">":
            in_angle = False
        elif ch == "," and not in_angle:
            entries.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    entries.append("".join(buf))
    return [e.strip() for e in entries if e.strip()]


def parse_link_format(text: str, original_url: str | None = None) -> TimeMap:
    """`application/link-format` を `TimeMap` にする。"""
    mementos: list[Memento] = []
    found_original = original_url

    for entry in _split_entries(text):
        m = _ENTRY.match(entry)
        if not m:
            continue
        uri = m.group("uri").strip()
        params = {
            p.group("key").lower(): (
                p.group("qval") if p.group("qval") is not None else p.group("val") or ""
            )
            for p in _PARAM.finditer(m.group("params"))
        }
        rels = tuple(params.get("rel", "").split())

        if "original" in rels and found_original is None:
            found_original = uri
        if "memento" not in rels:
            continue

        ts_match = _TS_IN_URL.search(uri)
        if params.get("datetime"):
            dt = parsedate_to_datetime(params["datetime"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            dt = dt.astimezone(UTC)
        elif ts_match:
            dt = _parse_timestamp(ts_match.group(1))
        else:
            continue

        timestamp = ts_match.group(1) if ts_match else dt.strftime("%Y%m%d%H%M%S")
        mementos.append(Memento(url=uri, timestamp=timestamp, datetime=dt, rels=rels))

    # 同一タイムスタンプの重複（first/last と memento の二重掲載）を潰して時系列に並べる
    unique = {m.timestamp: m for m in mementos}
    ordered = tuple(sorted(unique.values(), key=lambda m: m.datetime))
    return TimeMap(original_url=found_original or "", mementos=ordered)


def _encoding_hint(original_url: str) -> str:
    """パーセントエンコードを含むURLで TimeMap が 500 を返す既知の不具合への案内。

    例: `http://.../paper%2069.pdf` は TimeMap も TimeGate も 500 になるが、
    生データの取得（閲覧用HTML → `id_`）は問題なく通る。
    """
    if "%" not in original_url:
        return ""
    return (
        "\nヒント: パーセントエンコードを含むURLでは WARP の TimeMap / TimeGate が"
        " 500 を返す既知の挙動がある。収集日時を --at で明示すれば取得自体は可能。"
    )


def get_timemap(client: WarpClient, original_url: str) -> TimeMap:
    """WARP から TimeMap を取得する。収集されていなければ `NotArchivedError`。"""
    try:
        response = client.get(timemap_url(original_url), accept="application/link-format")
    except WarpHTTPError as exc:
        raise NotArchivedError(
            f"TimeMap を取得できない: {original_url} ({exc})" + _encoding_hint(original_url)
        ) from exc

    if response.status_code == 404:
        raise NotArchivedError(f"WARP に収集されていない: {original_url}")
    if response.status_code != 200:
        raise WarpHTTPError(response.status_code, str(response.url))

    timemap = parse_link_format(response.text, original_url)
    if not timemap:
        raise NotArchivedError(f"収集回が1件も無い: {original_url}")
    return timemap
