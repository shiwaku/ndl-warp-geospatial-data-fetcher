"""warpgeo の例外。"""

from __future__ import annotations


class WarpError(Exception):
    """warpgeo の基底例外。"""


class WarpHTTPError(WarpError):
    """WARP が期待しないステータスを返した。"""

    def __init__(self, status_code: int, url: str, message: str | None = None) -> None:
        self.status_code = status_code
        self.url = url
        super().__init__(message or f"HTTP {status_code}: {url}")


class WarpBlockedError(WarpHTTPError):
    """レート超過などでWARPに弾かれた（429 / 503）。

    WARPヘルプに「大規模・継続的なリクエストはIPブロックの対象」と明記されている。
    これが出たら間隔を空けること。
    """


class NotArchivedError(WarpError):
    """そのURLはWARPに収集されていない（TimeMap が空）。"""


class CollectionIdNotFoundError(WarpError):
    """閲覧用HTMLからコレクションIDを取り出せなかった。

    生データ取得には `/{コレクションID}/{ts}id_/` 形式が必要で、
    コレクションIDは閲覧用HTML内の iframe からしか得られない。
    WARP側のHTML構造が変わるとここが壊れる。
    """


class WrapperResponseError(WarpError):
    """生データを要求したのに閲覧用HTMLラッパーが返ってきた。

    黙って保存すると「HTMLをzipとして保存した壊れたデータ」が静かに混ざるため、
    必ず失敗として扱う。
    """
