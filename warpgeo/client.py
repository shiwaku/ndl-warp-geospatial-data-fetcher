"""WARP への HTTP アクセス。

**礼儀を性能より優先する。** 公開される道具である以上、不特定多数がこれで
WARP を叩く。WARPヘルプは「大規模・継続的なリクエストはIPブロックの対象」と
明記しており、robots.txt も `/web/` `/20` `/collections/` を Disallow している。

したがってこのクライアントは:

  * 直列にしか動かない（並列取得はオプションとしても提供しない）
  * 既定で 1 リクエスト 2 秒間隔
  * User-Agent に必ずプロジェクトURLを含めて名乗る
  * 429 / 503 は Retry-After に従い、それでも続くなら諦める
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from .errors import WarpBlockedError, WarpHTTPError
from .meta import PROJECT_URL, __version__

WARP_BASE = "https://warp.ndl.go.jp"
DEFAULT_RATE = 2.0
DEFAULT_TIMEOUT = 180.0
DEFAULT_RETRIES = 3

log = logging.getLogger("warpgeo")


def default_user_agent() -> str:
    """既定の User-Agent。WARP 側から誰が叩いているか分かるようにする。"""
    return f"warpgeo/{__version__} (+{PROJECT_URL})"


class WarpClient:
    """レート制限付きの WARP クライアント。

    Args:
        rate: リクエスト間の最小秒数。既定 2.0。小さくするなら自己責任。
        user_agent: 上書き可能だが、既定は必ず名乗る形にしてある。
    """

    def __init__(
        self,
        *,
        base_url: str = WARP_BASE,
        user_agent: str | None = None,
        rate: float = DEFAULT_RATE,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.rate = max(0.0, rate)
        self.retries = retries
        self.user_agent = user_agent or default_user_agent()
        self._last_request = 0.0
        self._http = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            # 言語を明示しないと WARP は英語UIを返し、リンクが /en/web/... になる。
            headers={"User-Agent": self.user_agent, "Accept-Language": "ja"},
            transport=transport,
        )

    # -- コンテキストマネージャ ------------------------------------------------

    def __enter__(self) -> WarpClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # -- 内部 ------------------------------------------------------------------

    def _throttle(self) -> None:
        if self.rate <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.rate:
            time.sleep(self.rate - elapsed)

    @staticmethod
    def _retry_after(response: httpx.Response, fallback: float) -> float:
        raw = response.headers.get("Retry-After")
        if raw:
            try:
                return max(float(raw), fallback)
            except ValueError:
                pass
        return fallback

    def absolute(self, url_or_path: str) -> str:
        if url_or_path.startswith(("http://", "https://")):
            return url_or_path
        return f"{self.base_url}/{url_or_path.lstrip('/')}"

    # -- 公開API ---------------------------------------------------------------

    def get(self, url_or_path: str, *, accept: str | None = None) -> httpx.Response:
        """GET する。5xx とネットワークエラーはリトライ、4xx は即座に諦める。

        アーカイブURLは `https://warp.ndl.go.jp/{...}/http://example.jp/a.zip` のように
        パス中に生の `http://` を含む。httpx に正規化させると壊れるため、
        `httpx.URL` を経由せず文字列のまま渡している。
        """
        return self._request("GET", url_or_path, accept=accept)

    def head(self, url_or_path: str, *, accept: str | None = None) -> httpx.Response:
        """HEAD する。本文を落とさずに大きさと種別だけ見たいときに使う。

        WARP は生データURL (`/{コレクションID}/{ts}id_/`) への HEAD に
        `Content-Length` と `Content-Type` を付けて 200 を返す（実測）。
        収集回ごとの中身の充実度を、ダウンロードせずに比べられる。
        `Range` は受け付けない（404 が返る）ので、部分取得はできない。
        """
        return self._request("HEAD", url_or_path, accept=accept)

    def _request(
        self, method: str, url_or_path: str, *, accept: str | None = None
    ) -> httpx.Response:
        url = self.absolute(url_or_path)
        headers = {"Accept": accept} if accept else None
        backoff = 2.0
        last_exc: Exception | None = None

        for attempt in range(self.retries):
            self._throttle()
            try:
                response = self._http.request(method, url, headers=headers)
                self._last_request = time.monotonic()
            except httpx.HTTPError as exc:  # 接続断・タイムアウト等
                last_exc = exc
                log.debug("通信エラー (%d/%d): %s", attempt + 1, self.retries, exc)
                time.sleep(backoff)
                backoff *= 2
                continue

            if response.status_code in (429, 503):
                wait = self._retry_after(response, backoff)
                if attempt == self.retries - 1:
                    raise WarpBlockedError(
                        response.status_code,
                        url,
                        f"HTTP {response.status_code}: WARP に絞られている。"
                        "間隔を空けて再実行すること。",
                    )
                log.warning("HTTP %d — %.0f 秒待つ", response.status_code, wait)
                time.sleep(wait)
                backoff *= 2
                continue

            if 500 <= response.status_code < 600:
                if attempt == self.retries - 1:
                    raise WarpHTTPError(response.status_code, url)
                time.sleep(backoff)
                backoff *= 2
                continue

            return response

        raise WarpHTTPError(0, url, f"リトライ上限に達した: {last_exc}")
