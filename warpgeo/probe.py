"""収集回ごとの中身を、ダウンロードせずに比べる。

同じURLでも収集回によって中身は違う。配布開始直後でまだ一部しか置かれていない回、
サイト閉鎖の直前で既にファイルが消えている回（エラーページが保存されている）、
そして実体が揃っている回が混ざる。TimeMap は日時しか返さないので、
**どの回が充実しているかは日時からは判らない。**

WARP は生データURLへの HEAD に `Content-Length` と `Content-Type` を付けて返す（実測）。
本文を落とさずに大きさと種別だけ見られるので、収集回の比較に使える。

ただし**タダではない。** 生データURLを組むにはコレクションIDが要り、それは閲覧用HTML
（36KB程度）からしか取れない。1つの収集回を測るのに 2リクエスト（HTML + HEAD）かかる。
だから既定では全回を測らず、時系列に散らして標本を取る。

サイズはあくまで**代用の指標**。中身が正しいかは `identify` で確かめること。
"""

from __future__ import annotations

from dataclasses import dataclass

from .client import WarpClient
from .errors import WarpError
from .resolve import CaptureResolver
from .timemap import Memento, TimeMap

DEFAULT_LIMIT = 5


@dataclass(frozen=True)
class Probe:
    """1つの収集回を HEAD で測った結果。"""

    memento: Memento
    status: int | None = None
    size: int | None = None
    content_type: str | None = None
    error: str | None = None

    @property
    def timestamp(self) -> str:
        return self.memento.timestamp

    @property
    def is_html(self) -> bool:
        """データを頼んだのに HTML が返る＝収集時点でファイルが無かった見込み。"""
        return bool(self.content_type and "text/html" in self.content_type.lower())

    @property
    def usable(self) -> bool:
        return self.error is None and self.status == 200 and not self.is_html and bool(self.size)

    def to_dict(self) -> dict[str, object]:
        return {
            "timestamp": self.timestamp,
            "memento_datetime": self.memento.datetime.isoformat(),
            "status": self.status,
            "size": self.size,
            "content_type": self.content_type,
            "error": self.error,
            "usable": self.usable,
        }


def sample(mementos: tuple[Memento, ...] | list[Memento], limit: int | None) -> list[Memento]:
    """時系列に散らして標本を取る。**最古と最新は必ず含める。**

    両端は外れ値になりやすい（まだ置かれていない／もう消えている）。
    避けるべき回を見つけるためにこそ、両端を測る値打ちがある。
    """
    items = list(mementos)
    if limit is None or limit >= len(items):
        return items
    if limit <= 1:
        return items[-1:]
    step = (len(items) - 1) / (limit - 1)
    picked = sorted({round(i * step) for i in range(limit)})
    return [items[i] for i in picked]


def probe_captures(
    client: WarpClient,
    timemap: TimeMap,
    *,
    limit: int | None = DEFAULT_LIMIT,
    resolver: CaptureResolver | None = None,
) -> list[Probe]:
    """収集回を HEAD で測る。1回につき 2リクエスト（閲覧用HTML + HEAD）。

    1回失敗しても止めない。「この回だけ壊れている」ことが分かるのも収穫なので、
    理由を添えて結果に残す。
    """
    resolver = resolver or CaptureResolver(client)
    results: list[Probe] = []

    for memento in sample(timemap.mementos, limit):
        try:
            capture = resolver.resolve(timemap.original_url, memento.timestamp)
            response = client.head(capture.raw_url)
        except WarpError as exc:
            results.append(Probe(memento, error=str(exc)))
            continue

        length = response.headers.get("content-length")
        results.append(
            Probe(
                memento,
                status=response.status_code,
                size=int(length) if length and length.isdigit() else None,
                content_type=response.headers.get("content-type"),
            )
        )
    return results


def recommend(probes: list[Probe]) -> Probe | None:
    """測った中から1つ薦める。**最大サイズの回。同点なら最も古い回。**

    サイズを基準にするのは「実体が揃っている回ほど大きい」という経験則による。
    同点を古いほうに倒すのは、中身が同じなら配布当時の姿に近いほうを採るため。

    これは助言であって判定ではない。中身が正しいかは `identify` が決める。
    """
    usable = [p for p in probes if p.usable]
    if not usable:
        return None
    largest = max(p.size or 0 for p in usable)
    return next(p for p in usable if p.size == largest)


def all_same_size(probes: list[Probe]) -> bool:
    """測った回がすべて同じ大きさか。

    実データではこれが普通に起きる（一度置かれたきり更新されていないファイル）。
    そのとき「最大サイズの回」と言うのは正確でない。どれを選んでも同じ、と伝えるべき。
    """
    sizes = {p.size for p in probes if p.usable}
    return len(sizes) == 1


def notes_for(probe: Probe, probes: list[Probe]) -> list[str]:
    """その回について、利用者に伝えるべきこと。"""
    notes: list[str] = []
    if probe.error:
        notes.append(probe.error)
        return notes
    if probe.is_html:
        notes.append("データではなくHTMLが返る（収集時点でファイルが無かった見込み）")
        return notes
    if probe.status != 200:
        notes.append(f"HTTP {probe.status}")
        return notes

    sizes = [p.size for p in probes if p.usable and p.size]
    if probe.size and sizes and probe.size < max(sizes) / 2:
        notes.append("最大の回の半分未満（中身が欠けている可能性）")
    return notes
