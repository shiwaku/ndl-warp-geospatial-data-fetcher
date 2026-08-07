"""コレクションIDの解決。

生データを返すのは `/{コレクションID}/{ts}id_/{原URL}` だけで、
`/web/{ts}id_/` は 500 を返す。そしてコレクションIDは TimeMap に載っていない。
唯一の入手経路が閲覧用HTML内の iframe:

    <iframe ... id="pywb-frame" class="warp-frame" src="/20090319/20090217012940/http://...">

つまり生データ1本につき HTML 1本（36KB程度）を余計に取ることになる。
ただしコレクションIDは (サイト, 収集回) 単位なので、同一クロール内では使い回せる。
ここをキャッシュするかどうかで、WARP に投げるリクエスト数がほぼ半分違う。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .client import WarpClient
from .errors import CollectionIdNotFoundError
from .urls import raw_url, wrapper_url

log = logging.getLogger("warpgeo")

_IFRAME_TAG = re.compile(r"<iframe\b[^>]*>", re.IGNORECASE | re.S)
_SRC_ATTR = re.compile(r"""src\s*=\s*["']/(\d{8})/(\d{14})[a-z]{0,2}_?/""", re.IGNORECASE)
_ANY_ARCHIVE_PATH = re.compile(r"/(\d{8})/(\d{14})[a-z]{0,2}_?/https?:")


@dataclass(frozen=True)
class Capture:
    """特定の収集回。これが揃って初めて生データのURLを組める。"""

    original_url: str
    collection_id: str
    timestamp: str

    @property
    def raw_url(self) -> str:
        return raw_url(self.collection_id, self.timestamp, self.original_url)


def extract_collection_id(html: str) -> tuple[str, str] | None:
    """閲覧用HTMLから `(コレクションID, 収集日時)` を取り出す。

    pywb の iframe を優先する。WARP 側のHTML構造が変わった場合に備え、
    見つからなければ本文中のアーカイブパス全般から拾う。
    """
    for tag in _IFRAME_TAG.finditer(html):
        chunk = tag.group(0)
        if "pywb-frame" not in chunk and "warp-frame" not in chunk:
            continue
        if m := _SRC_ATTR.search(chunk):
            return m.group(1), m.group(2)

    if m := _ANY_ARCHIVE_PATH.search(html):
        log.debug("iframe から取れず、本文中のアーカイブパスから拾った")
        return m.group(1), m.group(2)
    return None


class CaptureResolver:
    """コレクションIDを解決し、(ホスト, 収集日時) 単位でキャッシュする。

    キャッシュは楽観的。WARP は要求した日時に最も近い収集へ丸めるため、
    同じホスト・同じ要求日時でも URL によって丸め先が違うことがありうる。
    そのため `fetch` 側は、キャッシュ由来のコレクションIDで 404 になったら
    そのURL単独で解決し直す（`resolve(..., use_cache=False)`）。
    """

    def __init__(self, client: WarpClient) -> None:
        self.client = client
        self._cache: dict[tuple[str, str], tuple[str, str]] = {}
        self.requests_saved = 0

    @staticmethod
    def _cache_key(original_url: str, timestamp: str) -> tuple[str, str]:
        return (urlsplit(original_url).hostname or "", timestamp)

    def resolve(self, original_url: str, timestamp: str, *, use_cache: bool = True) -> Capture:
        key = self._cache_key(original_url, timestamp)
        if use_cache and key in self._cache:
            collection_id, resolved_ts = self._cache[key]
            self.requests_saved += 1
            return Capture(original_url, collection_id, resolved_ts)

        response = self.client.get(wrapper_url(timestamp, original_url))
        if response.status_code != 200:
            raise CollectionIdNotFoundError(
                f"閲覧用HTMLを取得できない (HTTP {response.status_code}): "
                f"{original_url} @ {timestamp}"
            )

        found = extract_collection_id(response.text)
        if not found:
            raise CollectionIdNotFoundError(
                f"閲覧用HTMLにコレクションIDが見つからない: {original_url} @ {timestamp}。"
                "WARP 側のHTML構造が変わった可能性がある"
            )

        collection_id, resolved_ts = found
        self._cache[key] = found
        self._cache[self._cache_key(original_url, resolved_ts)] = found
        if resolved_ts != timestamp:
            log.debug("収集日時が %s → %s に丸められた", timestamp, resolved_ts)
        return Capture(original_url, collection_id, resolved_ts)
